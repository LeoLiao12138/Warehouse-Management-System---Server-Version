import sqlite3
import os
import sys
import pandas as pd
import threading
import time
import urllib.request
import secrets
import signal
from flask import Flask, render_template, request, redirect, url_for, flash, abort
from datetime import datetime
from werkzeug.serving import make_server

app = Flask(__name__)
# 保留原有 session secret
app.secret_key = 'secret_key_for_session'

# 全局 server 对象，占位用于优雅关闭
srv = None

# 确定数据库文件放在脚本/可执行文件同一目录下，便于打包后保持资源在同一文件夹
if getattr(sys, 'frozen', False):
    base_dir = os.path.dirname(sys.executable)
else:
    base_dir = os.path.dirname(os.path.abspath(__file__))

DB_NAME = os.path.join(base_dir, 'wms.db')

# 初始化数据库
def init_db():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    # 更新后的表结构：增加 locked_stock，去掉 status
    c.execute('''CREATE TABLE IF NOT EXISTS materials (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    safety_stock INTEGER DEFAULT 0,
                    current_stock INTEGER DEFAULT 0,
                    locked_stock INTEGER DEFAULT 0
                )''') 
    
    c.execute('''CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    material_code TEXT,
                    material_name TEXT,
                    action_type TEXT,
                    quantity INTEGER,
                    action_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )''')
    conn.commit()
    conn.close()

def get_db_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn

@app.route('/')
def index():
    query = request.args.get('query', '')
    conn = get_db_connection()
    if query:
        sql = "SELECT *, (current_stock - locked_stock) as available_stock FROM materials WHERE code LIKE ? OR name LIKE ? OR category LIKE ? ORDER BY current_stock DESC"
        materials = conn.execute(sql, (f'%{query}%', f'%{query}%', f'%{query}%')).fetchall()
    else:
        # 动态计算可用库存 = 总库存 - 封库库存
        materials = conn.execute('SELECT *, (current_stock - locked_stock) as available_stock FROM materials ORDER BY current_stock DESC').fetchall()
    conn.close()
    # 提供 shutdown token 到模板（仅在本机会显示退出按钮）
    return render_template('index.html', materials=materials, search_query=query, shutdown_token=app.config.get('SHUTDOWN_TOKEN'))

# --- 1. 物料管理 & Excel 导入 ---
@app.route('/materials', methods=('GET', 'POST'))
def materials():
    if request.method == 'POST':
        # 手动添加逻辑
        code = request.form['code']
        name = request.form['name']
        category = request.form['category']
        safety_stock = int(request.form['safety_stock'])
        save_material(code, name, category, safety_stock)
        return redirect(url_for('materials'))
    
    conn = get_db_connection()
    materials = conn.execute('SELECT * FROM materials').fetchall()
    conn.close()
    return render_template('materials.html', materials=materials)

@app.route('/upload_excel', methods=['POST'])
def upload_excel():
    file = request.files.get('file')
    if not file:
        flash('未选择文件', 'danger')
        return redirect(url_for('materials'))

    try:
        # 读取Excel，假设第一行是标题，从第二行开始读
        # usecols=[1,2,3,4] 对应 Excel 的 B, C, D, E 列 (索引从0开始)
        df = pd.read_excel(file, header=0, usecols=[1, 2, 3, 4])
        df.columns = ['code', 'name', 'category', 'safety_stock'] # 强制重命名列以便处理

        success_count = 0
        for index, row in df.iterrows():
            # 数据清洗：确保不为空
            if pd.isna(row['code']): continue
            
            try:
                save_material(str(row['code']), str(row['name']), str(row['category']), int(row['safety_stock']))
                success_count += 1
            except Exception as e:
                print(f"Error importing row {index}: {e}")
        
        flash(f'成功导入 {success_count} 条物料信息！', 'success')
    except Exception as e:
        flash(f'Excel 解析失败: {str(e)}', 'danger')

    return redirect(url_for('materials'))

def save_material(code, name, category, safety_stock):
    conn = get_db_connection()
    try:
        conn.execute('INSERT INTO materials (code, name, category, safety_stock) VALUES (?, ?, ?, ?)',
                     (code, name, category, safety_stock))
        conn.commit()
        flash(f'物料 {code} 添加成功', 'success')
    except sqlite3.IntegrityError:
        # 如果存在，也可以选择更新，这里仅提示跳过
        flash(f'物料编号 {code} 已存在，已跳过', 'warning')
    finally:
        conn.close()

# --- 新增：修改物料信息 ---
@app.route('/update_material', methods=['POST'])
def update_material():
    original_code = request.form['original_code'] # 原始编号（用于查找）
    new_code = request.form['code'] # 新编号（允许修改）
    name = request.form['name']
    category = request.form['category']
    safety_stock = int(request.form['safety_stock'])

    conn = get_db_connection()
    try:
        # 允许修改编号 code，同时同步历史表 material_code 字段
        conn.execute('UPDATE materials SET code=?, name=?, category=?, safety_stock=? WHERE code=?',
                     (new_code, name, category, safety_stock, original_code))
        conn.execute('UPDATE history SET material_code=? WHERE material_code=?', (new_code, original_code))
        conn.commit()
        flash(f'物料 {original_code} 信息更新成功！', 'success')
    except Exception as e:
        flash(f'更新失败: {str(e)}', 'danger')
    finally:
        conn.close()
    return redirect(url_for('materials'))

# --- 新增：删除物料 ---
@app.route('/delete_material/<code>')
def delete_material(code):
    conn = get_db_connection()
    # 检查是否有库存，有库存通常不允许直接删除，防止数据混乱
    mat = conn.execute('SELECT current_stock, locked_stock FROM materials WHERE code = ?', (code,)).fetchone()
    
    if mat:
        if mat['current_stock'] > 0 or mat['locked_stock'] > 0:
            flash(f'删除失败：物料 {code} 还有库存（或封库），请先清空库存！', 'danger')
        else:
            conn.execute('DELETE FROM materials WHERE code = ?', (code,)).fetchone()
            conn.commit()
            flash(f'物料 {code} 已删除', 'success')
    else:
        flash('物料不存在', 'danger')
        
    conn.close()
    return redirect(url_for('materials'))

# --- 2. 出入库操作 (已修改：保持查询状态) ---
@app.route('/operate', methods=['POST'])
def operate():
    code = request.form['code']
    action = request.form['action'] 
    qty = int(request.form['quantity'])
    # --- 关键修改点：获取当前的查询关键词 ---
    current_query = request.form.get('current_query', '') 

    conn = get_db_connection()
    mat = conn.execute('SELECT * FROM materials WHERE code = ?', (code,)).fetchone()
    
    if not mat:
        flash('物料不存在', 'danger')
    else:
        current = mat['current_stock']
        locked = mat['locked_stock']
        new_stock = current
        new_locked = locked
        log_action = ''

        if action == 'in':
            new_stock += qty
            log_action = '入库'
        elif action == 'out':
            if current < qty:
                flash(f'库存不足！当前总库存 {current}，需出库 {qty}', 'danger')
                conn.close()
                # 失败也要保持查询状态
                return redirect(url_for('index', query=current_query))
            
            deduct_from_locked = 0
            if locked > 0:
                if locked >= qty:
                    deduct_from_locked = qty
                else:
                    deduct_from_locked = locked
            
            new_locked -= deduct_from_locked
            new_stock -= qty
            log_action = '出库'
            if deduct_from_locked > 0:
                flash(f'注意：本次出库优先扣除了 {deduct_from_locked} 个封库库存', 'info')

        conn.execute('UPDATE materials SET current_stock = ?, locked_stock = ? WHERE code = ?', 
                     (new_stock, new_locked, code))
        conn.execute('INSERT INTO history (material_code, material_name, action_type, quantity, action_time) VALUES (?, ?, ?, ?, ?)',
                     (mat['code'], mat['name'], log_action, qty, datetime.now()))
        conn.commit()
        flash(f'{log_action} 成功', 'success')
        
    conn.close()
    # --- 关键修改点：跳转时带上 query 参数 ---
    return redirect(url_for('index', query=current_query))

# --- 3. 封库/解封操作 (已修改：保持查询状态) ---
@app.route('/lock_operate', methods=['POST'])
def lock_operate():
    code = request.form['code']
    action = request.form['action'] 
    qty = int(request.form['quantity'])
    # --- 关键修改点：获取当前的查询关键词 ---
    current_query = request.form.get('current_query', '')

    conn = get_db_connection()
    mat = conn.execute('SELECT * FROM materials WHERE code = ?', (code,)).fetchone()

    if mat:
        current = mat['current_stock']
        locked = mat['locked_stock']
        available = current - locked
        
        new_locked = locked
        
        if action == 'lock':
            if qty > available:
                flash(f'封库失败：可用库存不足！当前可用 {available}', 'danger')
            else:
                new_locked += qty
                flash(f'成功封库 {qty} 个', 'success')
                conn.execute('INSERT INTO history (material_code, material_name, action_type, quantity, action_time) VALUES (?, ?, ?, ?, ?)',
                     (mat['code'], mat['name'], '封库', qty, datetime.now()))

        elif action == 'unlock':
            if qty > locked:
                flash(f'解封失败：封库数量仅有 {locked}', 'danger')
            else:
                new_locked -= qty
                flash(f'成功解封 {qty} 个', 'success')
                conn.execute('INSERT INTO history (material_code, material_name, action_type, quantity, action_time) VALUES (?, ?, ?, ?, ?)',
                     (mat['code'], mat['name'], '解封', qty, datetime.now()))

        conn.execute('UPDATE materials SET locked_stock = ? WHERE code = ?', (new_locked, code))
        conn.commit()

    conn.close()
    # --- 关键修改点：跳转时带上 query 参数 ---
    return redirect(url_for('index', query=current_query))
@app.route('/history')
def history():
    conn = get_db_connection()
    logs = conn.execute('SELECT * FROM history ORDER BY action_time DESC').fetchall()
    conn.close()
    return render_template('history.html', logs=logs)


@app.route('/shutdown', methods=['POST'])
def shutdown():
    # 仅允许本机请求触发退出
    if request.remote_addr not in ('127.0.0.1', '::1'):
        abort(403)

    token = request.form.get('token') or request.args.get('token')
    if not token or token != app.config.get('SHUTDOWN_TOKEN'):
        abort(403)

    def _shutdown():
        global srv
        time.sleep(0.4)
        try:
            if srv:
                srv.shutdown()
        except Exception:
            pass

    threading.Thread(target=_shutdown, daemon=True).start()
    return 'Server shutting down...'

if __name__ == '__main__':
    init_db()

    # 生成一个短期 shutdown token，仅用于本地管理（pack 成 exe 后也有效，仅绑定本机）
    token = secrets.token_urlsafe(16)
    app.config['SHUTDOWN_TOKEN'] = token

    # 创建 WSGI server，这样我们可以通过 srv.shutdown() 优雅关闭
    host = '0.0.0.0'
    port = 5000

    srv = make_server(host, port, app)

    # 注册信号以在 Ctrl+C / kill 时优雅关闭
    def _handle_signal(signum, frame):
        try:
            if srv:
                srv.shutdown()
        except Exception:
            pass

    signal.signal(signal.SIGINT, _handle_signal)
    try:
        signal.signal(signal.SIGTERM, _handle_signal)
    except Exception:
        pass

    # 启动服务器线程
    server_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    server_thread.start()

    # 在服务器可达后自动打开浏览器（仅尝试本机）
    def _open_browser_when_ready(url, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            try:
                urllib.request.urlopen(url, timeout=1)
                webbrowser.open(url)
                return
            except Exception:
                time.sleep(0.2)
        print('Warning: 无法在超时时间内检测到服务器，未能自动打开浏览器')

    try:
        import webbrowser
        threading.Thread(target=_open_browser_when_ready, args=(f'http://127.0.0.1:{port}',), daemon=True).start()
    except Exception:
        pass

    # 显示 shutdown token（仅在开发/控制台可见），方便在需要时通过 curl 或浏览器触发退出
    try:
        print(f'SHUTDOWN TOKEN (本机可用): {token}')
    except Exception:
        pass

    # 阻塞等待 server 线程结束
    try:
        server_thread.join()
    except KeyboardInterrupt:
        try:
            if srv:
                srv.shutdown()
        except Exception:
            pass