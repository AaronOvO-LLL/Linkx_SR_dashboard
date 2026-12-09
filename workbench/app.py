#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""灵石解决方案工作台 · Demo 入口

启动： python app.py
依赖： pip install flask
"""
import os
import sys
import secrets
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from lxml.etree import XMLSyntaxError

from flask import (Flask, abort, flash, g, jsonify, make_response, redirect,
                   render_template, request, send_file, session, url_for)
from werkzeug.utils import safe_join

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import accounts, db, departments, extract, generate, repo, runtime  # noqa: E402
from core.config import (app_config, artifact_map, fields_by_group, field_config, field_map,  # noqa: E402
                         list_products, product_config)
from core.capabilities import has_capability  # noqa: E402
from core.paths import ROOT, STATIC_DIR  # noqa: E402
from core.validate import validate  # noqa: E402
from core.choices import choice_state  # noqa: E402
from services import artifacts as artifact_service  # noqa: E402
from services import survey as survey_service  # noqa: E402
from services import survey_export  # noqa: E402
from services import survey_import  # noqa: E402
from services import field_attachments  # noqa: E402
from core.field_conditions import required_now  # noqa: E402
from core.capabilities import CapabilityError  # noqa: E402
from services import audio as audio_service  # noqa: E402
from services import agent_chat  # noqa: E402
from services import proposal_ppt  # noqa: E402
from services import project_proposal  # noqa: E402
from services import solution_review  # noqa: E402
from core import product_catalog  # noqa: E402

CFG = app_config()

app = Flask(__name__, template_folder='templates', static_folder='static')
app.jinja_env.globals['choice_state'] = choice_state
app.secret_key = runtime.resolve_secret_key(CFG)
app.config['JSON_AS_ASCII'] = False
# 会话 Cookie 加固：HttpOnly 防脚本窃取，SameSite 防 CSRF。
# Secure 由 LS_COOKIE_SECURE 开关控制（默认关）——只有 HTTPS 真正上线后才开，
# 否则在明文 HTTP（本地或备案前的 IP 访问）下会导致登录后立即掉线。
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = runtime.cookie_secure()

# 放在密钥校验之后：生产环境缺密钥时应直接拒绝启动，不留任何落盘副作用。
departments.ensure_initialized()
# 在导入期而非 main() 里告警：生产走 wsgi.py + waitress，main() 不会被执行。
runtime.warn_insecure_departments(departments.unchanged_names())


# ---------------------------------------------------------------- 基础工具

def current_user():
    if 'current_user' not in g:
        user = accounts.get_user(session['user_id']) if session.get('user_id') else None
        g.current_user = user if (user and user['active'] and
                                  user['auth_version'] == session.get('auth_version')) else None
    return g.current_user


def csrf_token():
    if not session.get('csrf_token'):
        session['csrf_token'] = secrets.token_urlsafe(32)
    return session['csrf_token']


@app.before_request
def protect_personal_session():
    if request.endpoint in ('admin_product_save', 'admin_product_publish', 'admin_product_discard'):
        request.max_content_length = product_catalog.MAX_BYTES
    if request.endpoint == 'upload_field_attachment':
        request.max_content_length = 12 * 1024 * 1024
    if request.endpoint == 'survey_table_import':
        request.max_content_length = survey_import.MAX_BYTES + 64 * 1024
    if request.endpoint in ('safety_proposal', 'project_proposal_download'):
        request.max_content_length = 128 * 1024
    if request.endpoint == 'static':
        return None
    if session.get('user_id') and not current_user():
        clear_chat_identity()
        session.clear()
        if request.endpoint != 'login':
            return redirect(url_for('login'))
    # 兼容分部入口维持旧写接口；个人登录及个人账号的所有写操作都校验 token。
    if request.method == 'POST' and (current_user() or request.endpoint in ('survey_table_import', 'safety_proposal', 'project_proposal_download') or
            request.endpoint == 'register' or
            (request.endpoint == 'login' and 'username' in request.form)):
        supplied = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token', '')
        expected = session.get('csrf_token', '')
        if not expected or not secrets.compare_digest(supplied.encode('utf-8'), expected.encode('utf-8')):
            abort(403)


@app.after_request
def prevent_private_caching(response):
    if request.endpoint != 'static':
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Pragma'] = 'no-cache'
        response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


def current_dept():
    user = current_user()
    if session.get('user_id') and not user:
        return None
    key = user['dept_key'] if user else session.get('dept_key')
    if not key:
        return None
    return departments.find(key)


def require_dept():
    if not current_dept():
        return redirect(url_for('login'))
    return None


def flash_msg(msg, kind='ok'):
    session['_flash'] = {'msg': msg, 'kind': kind}


def pop_flash():
    return session.pop('_flash', None)


def load_pp(pp_id):
    """产品和文件继承项目权限，不能仅凭产品 ID 访问。"""
    pp = repo.get_pp(pp_id)
    if not pp:
        abort(404)
    project = load_project(pp['project_id'])
    return pp, project


def load_project(pid):
    """统一检查私密项目归属与历史项目分部，读写、录音和文件均复用此入口。"""
    project = repo.get_project(pid)
    if not project:
        abort(404)
    dept = current_dept()
    if not dept or not accounts.can_access(project, current_user(), dept['key']):
        abort(403)
    return project


def load_audio_job(pid, job_id):
    """先检查项目访问权，再校验录音确实属于该项目。"""
    project = load_project(pid)
    job = repo.get_audio_job(job_id)
    if not job or job['project_id'] != pid:
        abort(404)
    return project, job


app.jinja_env.globals['product_name'] = lambda t: product_config(t)['name']
app.jinja_env.globals['has_capability'] = has_capability
app.jinja_env.globals['audio_status_label'] = lambda s: repo.AUDIO_JOB_STATUS_LABELS.get(s, s)
app.jinja_env.globals['audio_status_tag'] = repo.audio_status_tag
app.jinja_env.globals['creator_label'] = accounts.creator_label
app.jinja_env.globals['department_name'] = lambda key: (departments.find(key) or {}).get('name', key)


@app.template_filter('hit_count')
def hit_count(stats_json):
    try:
        return repo.json.loads(stats_json or '{}').get('hit_fields', 0)
    except Exception:
        return 0


@app.template_filter('fromjson')
def fromjson_filter(s):
    try:
        return repo.json.loads(s or 'null')
    except Exception:
        return None


@app.template_filter('jval')
def jval_filter(s):
    """把字段的 JSON 存储值渲染为标量文本。"""
    try:
        v = repo.json.loads(s or 'null')
    except Exception:
        return ''
    return '' if (v is None or isinstance(v, (list, dict))) else v


@app.template_filter('tag_class')
def tag_class(status):
    return {'extracted': 'blue', 'confirmed': 'green', 'pending_confirm': 'orange',
            'required_missing': 'red', 'optional_missing': ''}.get(status, '')


@app.template_filter('ms_time')
def ms_time(value):
    total = max(0, int(value or 0))
    seconds, millis = divmod(total, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return '%02d:%02d:%02d.%03d' % (hours, minutes, seconds, millis)


# 同一个函数在页面里既当过滤器也当全局函数用，两种注册都补上
app.jinja_env.globals['tag_class'] = tag_class


@app.context_processor
def inject_globals():
    dept = current_dept()
    if dept:
        ensure_chat_identity()
    return {
        'app_cfg': CFG,
        'dept': dept,
        'user': current_user(),
        'csrf_token': csrf_token(),
        'chat_sid': session.get('chat_sid', ''),
        'chat_csrf': session.get('chat_csrf', ''),
        'flash_data': pop_flash(),
        'step_of': step_of,
    }


STEP_NAMES = ['账号入口', '项目中心', '项目与转写', '调研输入', '信息核对', '预览与生成', '结果中心']


def step_of(n):
    return {'names': STEP_NAMES, 'current': n}


# ---------------------------------------------------------------- 1. 分部入口

@app.route('/login', methods=['GET', 'POST'])
def login():
    depts = departments.config()['departments']
    if request.method == 'POST':
        if 'username' in request.form:
            try:
                user = accounts.authenticate(request.form.get('username', ''), request.form.get('password', ''))
            except ValueError as exc:
                return render_template('login.html', depts=depts, error=str(exc)), 400
            clear_chat_identity()
            session.clear()
            session.update(user_id=user['id'], auth_version=user['auth_version'], dept_key=user['dept_key'])
            csrf_token()
            return redirect(url_for('projects'))
        dept = departments.find(request.form.get('dept_key', ''))
        if dept and departments.verify(dept, request.form.get('password', '')):
            clear_chat_identity()
            session.clear()
            session['dept_key'] = dept['key']
            if not dept.get('changed'):
                flash_msg('当前仍在使用初始口令，建议尽快在「修改密码」中更换。', 'warn')
            return redirect(url_for('projects'))
        return render_template('login.html', depts=depts,
                               error='分部密码不正确，请重试。')
    if current_dept():
        return redirect(url_for('projects'))
    return render_template('login.html', depts=depts, error=None)


@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_dept():
        return redirect(url_for('projects'))
    error = None
    if request.method == 'POST':
        try:
            user = accounts.register_user(request.form.get('display_name', ''),
                                          request.form.get('phone', ''),
                                          request.form.get('dept_key', ''))
            flash_msg('注册成功！请使用手机号 %s 登录，初始密码为 %s。进入系统后可在“修改密码”中自行修改。' %
                      (user['username'], accounts.REGISTER_DEFAULT_PASSWORD))
            return redirect(url_for('login'))
        except ValueError as exc:
            error = str(exc)
    return render_template('register.html', depts=departments.config()['departments'],
                           default_password=accounts.REGISTER_DEFAULT_PASSWORD,
                           error=error), 400 if error else 200


@app.route('/logout', methods=['GET', 'POST'])
def logout():
    # 原分部链接继续兼容；个人账号退出必须使用带 token 的 POST。
    if request.method == 'GET' and current_user():
        abort(405)
    clear_chat_identity()
    session.clear()
    return redirect(url_for('login'))


# ---------------------------------------------------------------- 姜子牙聊天

def ensure_chat_identity():
    if not session.get('chat_sid'):
        session['chat_sid'] = secrets.token_urlsafe(32)
        session['chat_csrf'] = secrets.token_urlsafe(32)


def clear_chat_identity():
    agent_chat.store.discard(session.pop('chat_sid', None))
    session.pop('chat_csrf', None)


def chat_response(action):
    try:
        if not current_dept():
            raise agent_chat.ChatError('登录已失效，请重新登录分部后再聊天。', 401)
        ensure_chat_identity()
        if request.method == 'POST':
            supplied = request.headers.get('X-Chat-CSRF', '')
            if not secrets.compare_digest(supplied, session['chat_csrf']):
                raise agent_chat.ChatError('页面会话已更新，请刷新页面后重试。', 403)
            if not request.is_json:
                raise agent_chat.ChatError('请求格式不正确。')
            if request.content_length is None or request.content_length > 30000:
                raise agent_chat.ChatError('消息过长，请分段发送。', 413)
        result = action(session['chat_sid'], session.get('user_id') or session['dept_key'])
        response = jsonify(result)
    except agent_chat.ChatError as exc:
        response = jsonify(error=str(exc))
        response.status_code = exc.status
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/api/agent-chat', methods=['GET'])
def agent_chat_state():
    return chat_response(agent_chat.store.state)


@app.route('/api/agent-chat/messages', methods=['POST'])
def agent_chat_send():
    def send(sid, owner):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise agent_chat.ChatError('请求格式不正确。')
        return agent_chat.store.send(sid, owner, payload.get('content'), payload.get('generation'))
    return chat_response(send)


@app.route('/api/agent-chat/new', methods=['POST'])
def agent_chat_new():
    return chat_response(agent_chat.store.new)


@app.route('/password', methods=['GET', 'POST'])
def change_password():
    r = require_dept()
    if r:
        return r
    dept = current_dept()
    user = current_user()
    if request.method == 'POST':
        old = request.form.get('old_password', '')
        new = request.form.get('new_password', '')
        confirm = request.form.get('confirm_password', '')
        if not (accounts.verify_password(user['id'], old) if user else departments.verify(dept, old)):
            return render_template('password.html', error='原密码不正确。')
        if len(new) < (8 if user else 6) or len(new) > 128 or not new.strip():
            return render_template('password.html', error='新密码需为 %s–128 位，且不能全为空格。' % (8 if user else 6))
        if new != confirm:
            return render_template('password.html', error='两次输入的新密码不一致。')
        if user:
            updated = accounts.reset_password(user['id'], new, user['id'])
            clear_chat_identity()
            session.clear()
            session.update(user_id=user['id'], auth_version=updated['auth_version'], dept_key=updated['dept_key'])
            csrf_token()
        else:
            departments.set_password(dept['key'], new)
        flash_msg('密码已更新，请在下次登录时使用新密码。')
        return redirect(url_for('projects'))
    return render_template('password.html', error=None)


def require_admin():
    r = require_dept()
    if r:
        return r
    user = current_user()
    if not user or user['role'] not in ('admin', 'dept_admin'):
        abort(403)
    return None


def require_catalog_admin():
    r = require_dept()
    if r:
        return r
    if not current_user() or current_user()['role'] != 'admin':
        abort(403)


@app.route('/admin/products')
def admin_products():
    r = require_catalog_admin()
    if r:
        return r
    return render_template('product_manager.html', catalog_bootstrap=product_catalog.read())


@app.route('/admin/products/config')
def admin_product_config():
    r = require_catalog_admin()
    if r:
        return r
    return jsonify(product_catalog.read())


def catalog_action(action):
    r = require_catalog_admin()
    if r:
        return r
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or type(data.get('revision')) is not int:
        return jsonify(error='缺少有效的配置版本。'), 400
    actor = current_user()['username']
    try:
        if action == 'save':
            result = product_catalog.save(data.get('products'), data['revision'], actor, data.get('message', '保存配置'))
        elif action == 'publish':
            result = product_catalog.publish(data['revision'], actor)
        else:
            products = product_catalog.published_products()
            result = product_catalog.save(products, data['revision'], actor, '放弃未发布修改，恢复已发布配置')
        return jsonify(result)
    except product_catalog.CatalogConflict as exc:
        return jsonify(error=str(exc)), 409
    except (product_catalog.CatalogError, TypeError, KeyError, AttributeError, ValueError) as exc:
        return jsonify(error=str(exc)), 400


@app.route('/admin/products/config/save', methods=['POST'])
def admin_product_save():
    return catalog_action('save')


@app.route('/admin/products/config/publish', methods=['POST'])
def admin_product_publish():
    return catalog_action('publish')


@app.route('/admin/products/config/discard', methods=['POST'])
def admin_product_discard():
    return catalog_action('discard')


@app.route('/admin/users', methods=['GET', 'POST'])
def admin_users():
    r = require_admin()
    if r:
        return r
    error = None
    if request.method == 'POST':
        check_account_management(request.form.get('dept_key', ''), request.form.get('role', 'user'))
        try:
            accounts.create_user(request.form.get('username', ''), request.form.get('display_name', ''),
                                 request.form.get('dept_key', ''), request.form.get('password', ''),
                                 request.form.get('role', 'user'), current_user()['id'])
            flash_msg('个人账号已创建。')
            return redirect(url_for('admin_users'))
        except ValueError as exc:
            error = str(exc)
    actor = current_user()
    depts = departments.config()['departments']
    if actor['role'] != 'admin':
        depts = [d for d in depts if d['key'] == actor['dept_key']]
    return render_template('users.html', users=accounts.managed_users(actor),
                           can_manage=accounts.can_manage, depts=depts, error=error), 400 if error else 200


def check_account_management(dept_key, role, uid=None):
    actor = current_user()
    target = accounts.get_user(uid) if uid else {'dept_key': dept_key, 'role': role}
    if not target:
        abort(404)
    if not accounts.can_manage(actor, target):
        abort(403)
    if actor['role'] != 'admin' and (dept_key != actor['dept_key'] or role != 'user'):
        abort(403)


@app.route('/admin/users/<uid>/update', methods=['POST'])
def admin_user_update(uid):
    r = require_admin()
    if r:
        return r
    check_account_management(request.form.get('dept_key', ''), request.form.get('role', 'user'), uid)
    try:
        accounts.update_user(uid, request.form.get('display_name', ''), request.form.get('dept_key', ''),
                             request.form.get('role', 'user'), request.form.get('active') == '1',
                             current_user()['id'])
        flash_msg('账号已更新，原有登录会话已失效。')
    except ValueError as exc:
        flash_msg(str(exc), 'warn')
    return redirect(url_for('admin_users'))


@app.route('/admin/users/<uid>/password', methods=['POST'])
def admin_user_password(uid):
    r = require_admin()
    if r:
        return r
    target = accounts.get_user(uid)
    if not target:
        abort(404)
    check_account_management(target['dept_key'], target['role'], uid)
    try:
        accounts.reset_password(uid, request.form.get('password', ''), current_user()['id'])
        flash_msg('密码已重置，原有登录会话已失效。')
    except ValueError as exc:
        flash_msg(str(exc), 'warn')
    return redirect(url_for('admin_users'))


@app.route('/docs')
def docs():
    r = require_dept()
    if r:
        return r
    # 版本更新说明以项目 docs/版本更新说明.md 为单一事实来源，
    # 改该 md 文件即可同步页面，无需改模板。
    changelog_html = ''
    md_path = os.path.normpath(os.path.join(ROOT, os.pardir, 'docs', '版本更新说明.md'))
    if os.path.isfile(md_path):
        with open(md_path, encoding='utf-8') as f:
            changelog_html = generate.md_to_html_fragment(f.read())
    return render_template('docs.html', changelog_html=changelog_html)


# ---------------------------------------------------------------- 2. 项目中心

@app.route('/')
def index():
    return redirect(url_for('projects') if current_dept() else url_for('login'))


@app.route('/projects')
def projects():
    r = require_dept()
    if r:
        return r
    dept = current_dept()
    kw = request.args.get('q', '').strip()
    view = request.args.get('view', 'active')
    if view == 'archived':
        rows = repo.list_projects(dept['key'], kw, archived=True, user=current_user())
    elif view == 'deleted':
        rows = repo.list_deleted(dept['key'], user=current_user())
        if kw:
            rows = [p for p in rows if kw in p['name'] or kw in p['customer_name']]
    else:
        rows = repo.list_projects(dept['key'], kw, archived=False, user=current_user())
    for row in rows:
        row['products'] = [solution_review.product_state(pp) for pp in repo.list_products(row['id'])]
    catalog = [p for p in list_products() if p.get('status') == 'active']
    return render_template('projects.html', rows=rows, kw=kw, view=view,
                           categories=repo.PROJECT_CATEGORIES, catalog=catalog, stages=solution_review.STAGES)


@app.post('/projects/<pid>/solution-review')
def project_solution_review(pid):
    reviewer = current_user()
    if not reviewer or reviewer['role'] != 'dept_admin':
        abort(403)
    project = load_project(pid)
    if project['dept_key'] != reviewer['dept_key']:
        abort(403)
    if project['deleted']:
        abort(404)

    products = [solution_review.product_state(pp, include_preview=True) for pp in repo.list_products(pid)]
    decisions = solution_review.DECISIONS
    decision = request.form.get('decision')
    error = None
    if decision is not None:
        if decision not in decisions:
            abort(400)
        state = next((item for item in products if item['id'] == request.form.get('product_id')), None)
        if not state:
            abort(404)
        if (request.form.get('review_token') == state['token'] and
                solution_review.record_decision(state, decision, reviewer)):
            flash_msg(f"{state['name']} · {decisions[decision][0]}")
            return redirect(url_for('projects', view='archived' if project['archived'] else 'active'), code=303)
        error = '资料或评审记录已更新，请从项目中心重新打开评审。'
    return render_template('solution_review.html', project=project, products=products,
                           decisions=decisions, review_error=error), 409 if error else 200


@app.route('/projects/create', methods=['POST'])
def project_create():
    r = require_dept()
    if r:
        return r
    dept = current_dept()
    name = request.form.get('name', '').strip()
    if not name:
        flash_msg('请填写项目名称。', 'warn')
        return redirect(url_for('projects'))
    visibility = request.form.get('visibility', 'private' if current_user() else 'department')
    if visibility not in ('private', 'department') or (visibility == 'private' and not current_user()):
        abort(400, description='请选择有效的项目可见范围；创建私密项目需登录个人账号。')
    p = repo.create_project(dept['key'], {
        'category': request.form.get('category', '外部项目'),
        'name': name,
        'customer_name': request.form.get('customer_name', '').strip(),
        'location': request.form.get('location', '').strip(),
        'owner': request.form.get('owner', '').strip(),
        'contact': request.form.get('contact', '').strip(),
    }, creator=current_user(), visibility=visibility)
    ptype = request.form.get('product_type', '').strip()
    if ptype:
        try:
            repo.ensure_product(p['id'], ptype)
        except Exception:
            flash_msg('项目已创建，但产品选择无效，请在项目概览中重新添加。', 'warn')
    # 一律回到项目概览：录音转写已是项目级动作，直接跳进产品调研页会让用户
    # 错过转写入口。
    return redirect(url_for('project_detail', pid=p['id']))


@app.route('/projects/<pid>/update', methods=['POST'])
def project_update(pid):
    r = require_dept()
    if r:
        return r
    project = load_project(pid)
    repo.update_project(pid, {
        'category': request.form.get('category', '外部项目'),
        'name': request.form.get('name', '').strip(),
        'customer_name': request.form.get('customer_name', '').strip(),
        'location': project['location'],
        'owner': request.form.get('owner', '').strip(),
        'contact': request.form.get('contact', '').strip(),
    })
    flash_msg('项目信息已保存。')
    return redirect(url_for('project_detail', pid=pid))


@app.route('/projects/<pid>/archive', methods=['POST'])
def project_archive(pid):
    r = require_dept()
    if r:
        return r
    load_project(pid)
    repo.archive_project(pid, request.form.get('undo') != '1')
    flash_msg('项目已归档。' if request.form.get('undo') != '1' else '项目已恢复。')
    return redirect(request.referrer or url_for('projects'))


@app.route('/projects/<pid>/delete', methods=['POST'])
def project_delete(pid):
    r = require_dept()
    if r:
        return r
    load_project(pid)
    mode = request.form.get('mode', 'soft')
    if mode == 'purge':
        repo.purge_project(pid)
        flash_msg('项目及其全部数据已彻底删除，不可恢复。', 'warn')
    else:
        repo.soft_delete_project(pid)
        flash_msg('项目已删除，可在「已删除」中恢复。')
    return redirect(request.referrer or url_for('projects'))


@app.route('/projects/<pid>/restore', methods=['POST'])
def project_restore(pid):
    r = require_dept()
    if r:
        return r
    load_project(pid)
    repo.restore_project(pid)
    flash_msg('项目已恢复。')
    return redirect(url_for('projects'))


@app.route('/projects/<pid>/copy', methods=['POST'])
def project_copy(pid):
    r = require_dept()
    if r:
        return r
    load_project(pid)
    new = repo.copy_project(pid, creator=current_user())
    flash_msg('已复制为「%s」，请修改名称。' % new['name'] if new else '复制失败。')
    return redirect(url_for('project_detail', pid=new['id']) if new else url_for('projects'))


# ---------------------------------------------------------------- 3. 项目概览与录音转写

@app.route('/projects/<pid>')
def project_detail(pid):
    r = require_dept()
    if r:
        return r
    project = load_project(pid)
    pps = []
    for pp in repo.list_products(pid):
        item = dict(pp)
        item['cfg'] = product_config(pp['product_type'])
        pct, st = repo.progress_of(pp['id'], pp['product_type'])
        item['progress'] = pct
        item['status_label'] = repo.PROJECT_STATUS_LABELS[st]
        item['stats'] = repo.field_stats(pp['id'], pp['product_type'])
        src = repo.latest_source(pp['id'])
        item['source_kind'] = src['kind'] if src else ''
        pps.append(item)
    # 进入项目概览即恢复未完成的转写任务：长任务可能跨越页面刷新和应用重启，
    # 只靠转写预览页恢复会让停在中间状态的任务无人认领。
    audio_jobs = repo.list_audio_jobs(pid)
    for job in audio_jobs:
        if job['status'] in repo.AUDIO_JOB_ACTIVE_STATUSES:
            audio_service.start_job(job['id'])
    selected = {p['product_type'] for p in pps}
    catalog = list_products()
    planned = []
    for c in catalog:
        if c['product_type'] not in selected:
            c = dict(c)
            c['is_planned'] = c.get('status') != 'active'
            planned.append(c)
    return render_template('project.html', project=repo.decorate_project(project),
                           pps=pps, planned=planned, proposal_options=project_proposal.options(pid),
                           categories=repo.PROJECT_CATEGORIES,
                           audio_jobs=audio_jobs,
                           transcript=repo.latest_project_transcript(pid),
                           asr_status=audio_service.configuration_status())


@app.route('/projects/<pid>/products/add', methods=['POST'])
def product_add(pid):
    r = require_dept()
    if r:
        return r
    load_project(pid)
    ptype = request.form.get('product_type', '')
    try:
        product_config(ptype)
    except Exception:
        flash_msg('未知的产品类型。', 'warn')
        return redirect(url_for('project_detail', pid=pid))
    try:
        repo.ensure_product(pid, ptype)
    except ValueError as exc:
        flash_msg(str(exc), 'warn')
        return redirect(url_for('project_detail', pid=pid))
    flash_msg('已添加产品。')
    return redirect(url_for('project_detail', pid=pid))


@app.route('/projects/<pid>/audio', methods=['POST'])
def audio_upload(pid):
    r = require_dept()
    if r:
        return r
    project = load_project(pid)
    uploaded = request.files.get('audio')
    if not uploaded:
        flash_msg('请选择录音文件。', 'warn')
        return redirect(url_for('project_detail', pid=pid))
    try:
        job = audio_service.create_job(project, uploaded)
    except Exception as exc:
        flash_msg(str(exc), 'warn')
        return redirect(url_for('project_detail', pid=pid))
    flash_msg('录音已接收，正在后台上传并转写。')
    return redirect(url_for('transcription_preview', pid=pid, job_id=job['id']))


@app.route('/projects/<pid>/audio/<job_id>/status')
def audio_job_status(pid, job_id):
    r = require_dept()
    if r:
        return jsonify({'ok': False, 'error': '未登录'}), 401
    _, job = load_audio_job(pid, job_id)
    audio_service.start_job(job_id)
    job = repo.get_audio_job(job_id)
    return jsonify({
        'ok': True, 'status': job['status'], 'message': job['status_message'],
        'error': job['error'],
        'preview_url': (url_for('transcription_preview', pid=pid, job_id=job_id)
                        if job['status'] in ('awaiting_preview', 'approved') else ''),
    })


@app.route('/projects/<pid>/audio/<job_id>')
def transcription_preview(pid, job_id):
    r = require_dept()
    if r:
        return r
    project, job = load_audio_job(pid, job_id)
    audio_service.start_job(job_id)
    job = repo.get_audio_job(job_id)
    try:
        segments = repo.json.loads(job['segments_json'] or '[]')
        corrections = repo.json.loads(job['corrections_json'] or '[]')
    except Exception:
        segments, corrections = [], []
    return render_template('transcription.html', project=project, job=job,
                           segments=segments, corrections=corrections,
                           pps=repo.list_products(pid))


@app.route('/projects/<pid>/audio/<job_id>/file')
def audio_file(pid, job_id):
    r = require_dept()
    if r:
        return r
    _, job = load_audio_job(pid, job_id)
    if not os.path.isfile(job['local_path']):
        abort(404)
    return send_file(job['local_path'], as_attachment=False,
                     download_name=job['original_name'], conditional=True)


@app.route('/projects/<pid>/audio/<job_id>/retry', methods=['POST'])
def audio_retry(pid, job_id):
    r = require_dept()
    if r:
        return r
    _, job = load_audio_job(pid, job_id)
    audio_service.retry_job(job)
    flash_msg('已重新提交转写任务。')
    return redirect(url_for('transcription_preview', pid=pid, job_id=job_id))


@app.route('/projects/<pid>/audio/<job_id>/approve', methods=['POST'])
def audio_approve(pid, job_id):
    r = require_dept()
    if r:
        return r
    _, job = load_audio_job(pid, job_id)
    if job['status'] not in ('awaiting_preview', 'approved'):
        flash_msg('请等待转写完成后再确认。', 'warn')
        return redirect(url_for('transcription_preview', pid=pid, job_id=job_id))
    try:
        text = audio_service.approve_transcript(job, request.form.get('transcript', ''))
    except audio_service.AudioServiceError as exc:
        flash_msg(str(exc), 'warn')
        return redirect(url_for('transcription_preview', pid=pid, job_id=job_id))
    flash_msg('转写稿已确认（%d 字），可在各产品调研页导入使用。' % len(text))
    return redirect(url_for('project_detail', pid=pid))


# ---------------------------------------------------------------- 4. 调研输入

app.add_template_filter(generate.table_cell_text, 'table_cell_text')


@app.get('/p/<pp_id>/survey-guide')
def survey_guide(pp_id):
    r = require_dept()
    if r:
        return r
    pp, _ = load_pp(pp_id)
    product_type = pp['product_type']
    model = field_config(product_type)
    download = request.args.get('download') == '1'
    response = make_response(render_template(
        'survey_guide.html', product=product_config(product_type),
        groups=fields_by_group(product_type), field_version=model['template_version'],
        pp_id=pp_id, download=download))
    response.headers['Cache-Control'] = 'no-store'
    if download:
        from urllib.parse import quote
        name = product_config(product_type)['name'].replace('/', '／') + '_踏勘条件及问题指引.html'
        response.headers['Content-Disposition'] = "attachment; filename=survey-guide.html; filename*=UTF-8''" + quote(name)
    return response


@app.route('/p/<pp_id>/survey', methods=['GET', 'POST'])
def survey(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    if request.method == 'POST':
        text = request.form.get('transcript', '')
        try:
            survey_service.save_transcript(pp, project, text)
        except survey_service.SurveyServiceError as exc:
            flash_msg(str(exc), 'warn')
            return redirect(url_for('survey', pp_id=pp_id))
        flash_msg('文字稿已保存，共 %d 字。' % len(text))
        return redirect(url_for('survey', pp_id=pp_id))
    runs = db.query('SELECT * FROM extraction_runs WHERE project_product_id=? '
                      'ORDER BY started_at DESC LIMIT 5', (pp_id,))
    return render_template('survey.html', pp=pp, project=project,
                           source=repo.latest_source(pp_id),
                           runs=runs, samples=_samples(pp['product_type']),
                           limits=CFG['extraction'],
                           transcript=repo.latest_project_transcript(project['id']),
                           llm_status=extract.llm_status(),
                           product=product_config(pp['product_type']))


@app.route('/p/<pp_id>/import-transcript', methods=['POST'])
def import_transcript(pp_id):
    """把项目级共享转写稿导入当前产品。

    导入与提取刻意分成两步：导入后用户仍有机会先修正明显的错字，再决定是否
    消耗大模型额度。
    """
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    try:
        _, row = survey_service.import_project_transcript(pp, project)
    except survey_service.SurveyServiceError as exc:
        flash_msg(str(exc), 'warn')
        return redirect(url_for('survey', pp_id=pp_id))
    flash_msg('已导入项目转写稿（%d 字），确认无误后即可开始结构化梳理。' % row['char_count'])
    return redirect(url_for('survey', pp_id=pp_id))


def _samples(product_type='safety_butler'):
    out = []
    from core.paths import SAMPLES_DIR
    sample_dir = os.path.join(SAMPLES_DIR, product_type)
    if not os.path.isdir(sample_dir):
        if product_type != 'safety_butler':
            return out
        sample_dir = SAMPLES_DIR
    for fn in sorted(os.listdir(sample_dir)):
        if fn.endswith('.md'):
            with open(os.path.join(sample_dir, fn), encoding='utf-8') as f:
                out.append({'name': fn, 'content': f.read(),
                            'label': '完整样例（信息充分）' if 'full' in fn else '残缺样例（缺必填项）'})
    return out


@app.route('/p/<pp_id>/extract', methods=['POST'])
def run_extract(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    try:
        stats, protected_count = survey_service.extract_latest_source(pp, project)
    except survey_service.SurveyServiceError as exc:
        flash_msg(str(exc), 'warn')
        return redirect(url_for('survey', pp_id=pp_id))
    msg = ('提取完成：命中 %d/%d 个字段' % (stats['hit_fields'], stats['total_fields']))
    if protected_count:
        msg += '，已保护 %d 个人工确认字段' % protected_count
    flash_msg(msg + '。')
    return redirect(url_for('review', pp_id=pp_id))


# ---------------------------------------------------------------- 5. 信息核对

@app.route('/p/<pp_id>/review')
def review(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    ptype = pp['product_type']
    values = repo.field_values(pp_id)
    conflicts = repo.shared_field_conflicts(pp_id)
    for candidates in conflicts.values():
        for candidate in candidates:
            source_pp = repo.get_pp(candidate['project_product_id'])
            candidate['product_name'] = (product_config(source_pp['product_type'])['name']
                                         if source_pp else '历史管家')
            try:
                value = repo.json.loads(candidate['value_json'])
                candidate['display'] = '、'.join(map(str, value)) if isinstance(value, list) else str(value)
            except (TypeError, ValueError):
                candidate['display'] = candidate['value_json']
    stats = repo.field_stats(pp_id, ptype)
    ok, issues = validate(pp_id, ptype)
    issue_map = {}
    for i in issues:
        issue_map.setdefault(i['field'], []).append(i)

    groups = []
    for g, fs in fields_by_group(pp):
        items = []
        for original_field in fs:
            f = dict(original_field, required=required_now(original_field, values))
            output_def = extract.rules_output_for(ptype, f)
            if output_def:
                from core import rules
                f = dict(f, rules_ui=rules.table_ui(ptype, output_def))
            row = values.get(f['key'])
            if row:
                row = dict(row, status=repo.field_status(row, f))
                if output_def:
                    row['value_json'] = repo.json.dumps(rules.materialize(
                        output_def, repo.json.loads(row['value_json'])), ensure_ascii=False)
            items.append({'def': f, 'row': row, 'issues': issue_map.get(f['key'], [])})
        groups.append({
            'def': g,
            'items': items,
            'miss': sum(1 for i in items if
                        (i['row'] and i['row']['status'] == 'required_missing') or
                        (not i['row'] and i['def'].get('required'))),
            'conf': sum(1 for i in items if i['row'] and i['row']['status'] == 'pending_confirm'),
        })

    return render_template('review.html', pp=pp, project=project, groups=groups,
                           stats=stats, ok=ok, issues=issues, conflicts=conflicts,
                           status_labels=repo.FIELD_STATUS_LABELS,
                           product=product_config(ptype),
                           run=repo.latest_extraction_run(pp_id),
                           legacy_fields=repo.legacy_fields(pp_id, ptype),
                           sections=field_config(pp).get('sections', []),
                           field_template_version=field_config(pp)['template_version'])


@app.route('/p/<pp_id>/attachments/<key>', methods=['POST'])
def upload_field_attachment(pp_id, key):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    try:
        field_attachments.upload(pp, project, key, request.files.get('file'),
            request.form.get('host', ''), request.form.get('description', ''), request.form.get('kind', ''))
        flash_msg('附件已保存。')
    except (field_attachments.AttachmentError, CapabilityError) as exc:
        flash_msg(str(exc), 'warn')
    return redirect(url_for('review', pp_id=pp_id))


@app.route('/p/<pp_id>/attachments/<key>/<token>')
def download_field_attachment(pp_id, key, token):
    r = require_dept()
    if r:
        return r
    pp, _ = load_pp(pp_id)
    try:
        path, name = field_attachments.download(pp, key, token)
    except (field_attachments.AttachmentError, CapabilityError):
        abort(404)
    return send_file(path, as_attachment=True, download_name=name, mimetype='application/octet-stream')


@app.route('/p/<pp_id>/attachments/<key>/<token>/remove', methods=['POST'])
def remove_field_attachment(pp_id, key, token):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    try:
        field_attachments.remove(pp, project, key, token)
        flash_msg('附件已删除。')
    except (field_attachments.AttachmentError, CapabilityError) as exc:
        flash_msg(str(exc), 'warn')
    return redirect(url_for('review', pp_id=pp_id))


@app.get('/p/<pp_id>/survey-table-template')
def survey_table_template(pp_id):
    r = require_dept()
    if r:
        return r
    pp, _ = load_pp(pp_id)
    if pp['product_type'] not in survey_import.TEMPLATES:
        abort(404)
    path = survey_import.template_path(pp['product_type'])
    return send_file(path, as_attachment=True, download_name=path.name)


@app.post('/p/<pp_id>/survey-table-import')
def survey_table_import(pp_id):
    r = require_dept()
    if r:
        return r
    pp, _ = load_pp(pp_id)
    if pp['product_type'] not in survey_import.TEMPLATES:
        abort(404)
    try:
        if request.form.get('replace') != 'yes':
            raise survey_import.SurveyImportError('请勾选确认替换现有清单。')
        survey_import.replace(pp, request.files.get('workbook'))
        flash_msg('设备清单已替换。请核对新清单，已有材料需重新生成。', 'ok')
    except survey_import.SurveyImportError as exc:
        flash_msg(str(exc), 'warn')
    return redirect(url_for('review', pp_id=pp_id))


@app.route('/p/<pp_id>/field', methods=['POST'])
def save_field(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    data = request.get_json(force=True) or {}
    try:
        status, ok, stats = survey_service.save_field_value(pp, project, data)
    except survey_service.SurveyServiceError as exc:
        return jsonify({'ok': False, 'error': str(exc)}), 400
    saved_rows = None
    if extract.rules_output_for(pp['product_type'], field_map(pp)[data['key']]):
        saved_rows = repo.json.loads(repo.field_values(pp_id)[data['key']]['value_json'])
    return jsonify({'ok': True, 'status': status,
                    'table_rows': saved_rows,
                    'status_label': repo.FIELD_STATUS_LABELS[status],
                    'validation_ok': ok,
                    'issues': validate(pp_id, pp['product_type'])[1],
                    'required_done': stats['required_done'],
                    'required_total': stats['required_total'],
                    'pending_confirm': stats['pending_confirm'],
                    'required_missing': stats['required_missing']})


@app.route('/p/<pp_id>/shared-field/resolve', methods=['POST'])
def resolve_shared_field(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    try:
        index = int(request.form.get('candidate', '-1'))
        survey_service.resolve_shared_field(pp, project, request.form.get('key', ''), index)
        flash_msg('已确认公共资料，本项目其他管家刷新后即可使用。')
    except (ValueError, survey_service.SurveyServiceError) as exc:
        flash_msg(str(exc), 'warn')
    return redirect(url_for('review', pp_id=pp_id))


# ---------------------------------------------------------------- 6. 预览与生成

@app.route('/p/<pp_id>/preview')
def preview(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    ptype = pp['product_type']
    ok, issues, ctx, adefs = artifact_service.build_preview(pp)
    return render_template('preview.html', pp=pp, project=project, groups=ctx['groups'],
                           ok=ok, issues=issues, artifacts=adefs,
                           product=product_config(ptype))


@app.route('/p/<pp_id>/generate', methods=['POST'])
def do_generate(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    keys = request.form.getlist('artifacts')
    try:
        results = artifact_service.generate_artifacts(pp, keys)
    except artifact_service.ArtifactServiceError as exc:
        flash_msg(str(exc), 'warn')
        if '必填校验' in str(exc):
            return redirect(url_for('review', pp_id=pp_id))
        return redirect(url_for('preview', pp_id=pp_id))
    failed = [x for x in results if x['status'] == 'failed']
    if failed:
        flash_msg('生成完成，但有 %d 项失败，可在结果中心单独重试。' % len(failed), 'warn')
    else:
        flash_msg('已生成 %d 项内容。' % len(results))
    return redirect(url_for('result', pp_id=pp_id))


@app.route('/p/<pp_id>/proposal-ppt', methods=['GET', 'POST'])
def safety_proposal(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    return redirect(url_for('project_detail', pid=project['id'], _anchor='proposal'), code=303)


@app.route('/projects/<pid>/proposal-ppt', methods=['POST'])
def project_proposal_download(pid):
    r = require_dept()
    if r:
        return r
    project = load_project(pid)
    selection = request.form.getlist('products')
    try:
        inputs = solution_review.proposal_inputs(pid, set(selection))
        stream = project_proposal.build(project, selection)
        if inputs != solution_review.proposal_inputs(pid, set(selection)):
            raise ValueError('生成期间项目资料已更新，请重新生成方案。')
        solution_review.record_proposal(inputs)
    except ValueError as exc:
        flash_msg(str(exc), 'warn')
        return redirect(url_for('project_detail', pid=pid, _anchor='proposal'), code=303)
    except (OSError, BadZipFile, ParseError, XMLSyntaxError, KeyError):
        app.logger.exception('项目方案 PPT 模板生成失败')
        flash_msg('暂时无法生成 PPT，请联系管理员检查方案模板。', 'warn')
        return redirect(url_for('project_detail', pid=pid, _anchor='proposal'), code=303)
    filename = project['name'].translate(str.maketrans(dict.fromkeys('/\\:*?"<>|', ' ')))
    return send_file(stream, mimetype=proposal_ppt.MIME_TYPE, as_attachment=True,
                     download_name=f'{filename} - 灵石系统完整方案（内部草稿）.pptx')


@app.route('/p/<pp_id>/regenerate', methods=['POST'])
def regenerate(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    key = request.form.get('artifact', '')
    try:
        res = artifact_service.regenerate_artifact(pp, key)
        flash_msg('重新生成成功。' if res['status'] == 'success' else '重新生成失败：%s' % res['error'],
                  'ok' if res['status'] == 'success' else 'warn')
    except artifact_service.ArtifactServiceError as exc:
        flash_msg(str(exc), 'warn')
    return redirect(url_for('result', pp_id=pp_id))


# ---------------------------------------------------------------- 7. 结果中心

@app.route('/p/<pp_id>/result')
def result(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    adefs = {k: v for k, v in artifact_map(pp['product_type']).items()}
    runs = []
    for x in repo.artifact_runs(pp_id):
        # 历史数据库可能保留已下线模块的生成记录。只展示当前产品契约中仍然
        # 存在的 artifact，既保留审计数据，也避免已删除模块重新出现在页面。
        if x['artifact_key'] not in adefs:
            continue
        item = dict(x)
        item['def'] = adefs.get(x['artifact_key'])
        item['files'] = repo.json.loads(x['files_json'] or '[]')
        runs.append(item)
    runs.sort(key=lambda x: (x['def'] or {}).get('order', 99))
    export = artifact_service.latest_current_export(pp)
    return render_template('result.html', pp=pp, project=project, runs=runs,
                           export=export, product=product_config(pp['product_type']))


@app.route('/p/<pp_id>/survey.xlsx')
def survey_excel(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    stream, filename = survey_export.export_survey(pp)
    return send_file(stream, mimetype=survey_export.MIME_TYPE,
                     as_attachment=True, download_name=filename)


@app.route('/p/<pp_id>/file/<artifact_key>/<path:filename>')
def artifact_file(pp_id, artifact_key, filename):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    # 先完成项目授权，再拒绝已下线类型，避免旧链接被材料状态检查误导向核对页。
    if artifact_key not in artifact_map(pp['product_type']):
        abort(404)
    try:
        artifact_service.require_valid_artifacts(pp)
        artifact_service.require_current_artifact(pp, artifact_key)
    except artifact_service.ArtifactServiceError as exc:
        flash_msg(str(exc), 'warn')
        return redirect(url_for('review', pp_id=pp_id))
    d = generate.artifact_output_dir(pp_id, artifact_key)
    # safe_join 阻止通过 ../ 越过当前生成物目录读取服务器上的其它文件。
    path = safe_join(d, filename)
    if not path or not os.path.isfile(path):
        abort(404)
    inline = request.args.get('mode', 'view') == 'view' and filename.endswith('.html')
    return send_file(path, as_attachment=not inline, download_name=filename)


@app.route('/p/<pp_id>/package', methods=['POST'])
def package(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    keys = request.form.getlist('artifacts') or None
    try:
        zip_path, file_name, manifest = artifact_service.package_artifacts(pp, keys)
    except Exception as e:
        flash_msg('打包失败：%s' % e, 'warn')
        return redirect(url_for('result', pp_id=pp_id))
    return send_file(zip_path, as_attachment=True, download_name=file_name)


@app.route('/p/<pp_id>/package/download')
def package_download(pp_id):
    r = require_dept()
    if r:
        return r
    pp, project = load_pp(pp_id)
    try:
        artifact_service.require_valid_artifacts(pp)
    except artifact_service.ArtifactServiceError as exc:
        flash_msg(str(exc), 'warn')
        return redirect(url_for('review', pp_id=pp_id))
    export = artifact_service.latest_current_export(pp)
    if not export or not os.path.isfile(export['file_path']):
        flash_msg('尚未生成打包文件。', 'warn')
        return redirect(url_for('result', pp_id=pp_id))
    return send_file(export['file_path'], as_attachment=True,
                     download_name=export['file_name'])


# ---------------------------------------------------------------- 启动

@app.errorhandler(404)
def not_found(e):
    return render_template('error.html', code=404, msg='页面或资源不存在。'), 404


@app.errorhandler(403)
def forbidden(e):
    return render_template('error.html', code=403, msg='无权访问该资源。'), 403


def main():
    db.init_db()
    host = runtime.resolve_host(CFG)
    port = runtime.resolve_port(CFG)
    url = 'http://%s:%d' % (host, port)
    print('=' * 52)
    print('  灵石解决方案工作台 Demo')
    print('  运行模式：%s' % runtime.mode())
    print('  访问地址：%s' % url)
    print('  数据目录：%s' % os.path.join(ROOT, 'data'))
    print('  停止服务：Ctrl + C')
    print('=' * 52)
    if runtime.is_production():
        print('  注意：当前为 Flask 开发服务器，生产环境请改用 waitress 承载（见 wsgi.py / deploy）。')
    if runtime.should_open_browser(CFG):
        import threading
        import webbrowser
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == '__main__':
    main()
