"""Run existing checks in a disposable copy; only reports survive the run."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import unittest

WORKBENCH = Path(__file__).resolve().parents[1]
STAGES = [('config', '严格配置检查'), ('unit', 'Python 自动化测试'), ('selftest', '主流程自测')]
COPY_DIRS = ('core', 'services', 'providers', 'config', 'templates', 'static', 'samples', 'tests', 'tools')
IGNORE = shutil.ignore_patterns('__pycache__', '.env*', '*.log', '*.db', '*.db-*', '*.bak', '*.pem', '*.key')


def prepare_copy(source, destination):
    destination.mkdir()
    for path in source.glob('*.py'):
        if path.is_symlink():
            raise RuntimeError('不复制链接文件：' + str(path))
        shutil.copy2(path, destination / path.name)
    for name in COPY_DIRS:
        folder = source / name
        if folder.exists():
            # A linked directory could silently reintroduce live data.
            if folder.is_symlink() or getattr(folder, 'is_junction', lambda: False)() or any(
                    p.is_symlink() or getattr(p, 'is_junction', lambda: False)() for p in folder.rglob('*')):
                raise RuntimeError('验证输入目录不能包含文件系统链接：' + name)
            shutil.copytree(folder, destination / name, ignore=IGNORE)
    config_path = destination / 'config' / 'app.json'
    config = json.loads(config_path.read_text(encoding='utf-8'))
    config['extraction']['provider'] = 'rule'
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    (destination / '.verification-copy').write_text('disposable\n', encoding='utf-8')
    (destination / 'data').mkdir()


def child_environment(temp_dir):
    # Allow only OS/interpreter essentials; never inherit business API credentials.
    allowed = {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'SYSTEMDRIVE',
               'PROGRAMFILES', 'PROGRAMFILES(X86)', 'COMMONPROGRAMFILES', 'APPDATA',
               'LOCALAPPDATA', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'LANG'}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(TEMP=str(temp_dir), TMP=str(temp_dir), TMPDIR=str(temp_dir),
               PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONNOUSERSITE='1',
               LS_ENV='development', LS_COOKIE_SECURE='false',
               LS_SESSION_SECRET='verification-only-session-key', LS_FORCE_EXTRACTION_PROVIDER='rule')
    return env


def offline_guard(event, args):
    if event in {'socket.connect', 'socket.getaddrinfo', 'socket.sendto', 'socket.bind', 'subprocess.Popen', 'os.system'}:
        raise RuntimeError('离线验证禁止网络访问、监听和启动外部进程：' + event)
    if event == 'winreg.OpenKey':
        # runtime_env may otherwise recover real API keys from the user registry.
        raise FileNotFoundError('离线验证不读取用户注册表')


def worker(stage):
    if not (WORKBENCH / '.verification-copy').is_file() or Path.cwd().resolve() != WORKBENCH:
        raise RuntimeError('检查只能在执行器创建的临时副本中运行')
    sys.path.insert(0, str(WORKBENCH))
    sys.addaudithook(offline_guard)
    if stage == 'config':
        sys.argv = ['check_config.py', '--strict']
        runpy.run_path(str(WORKBENCH / 'check_config.py'), run_name='__main__')
    elif stage == 'selftest':
        sys.argv = ['selftest.py']
        runpy.run_path(str(WORKBENCH / 'selftest.py'), run_name='__main__')
    else:
        loader = unittest.TestLoader()
        suite = unittest.TestSuite()
        for directory in ('tests', 'tools'):
            suite.addTests(loader.discover(str(WORKBENCH / directory), pattern='test_*.py',
                                          top_level_dir=str(WORKBENCH)))
        if suite.countTestCases() == 0:
            raise RuntimeError('未发现任何测试，不能报告通过')
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        stats = dict(tests=result.testsRun, failures=len(result.failures), errors=len(result.errors),
                     skipped=len(result.skipped), expected_failures=len(result.expectedFailures),
                     unexpected_successes=len(result.unexpectedSuccesses))
        (WORKBENCH / 'data' / 'unit-result.json').write_text(json.dumps(stats), encoding='utf-8')
        return 0 if result.wasSuccessful() else 1
    return 0


def write_report(directory, report):
    (directory / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# 项目一键验证报告', '', f"开始时间：{report['started_at']}",
             f"总体结果：{report['status']}", f"Python：{report['python']}",
             f"源码目录：{report['source']}", f"临时副本清理：{report['cleanup']}", '',
             '| 检查 | 结果 | 耗时（秒） | 日志 |', '| --- | --- | --- | --- |']
    for row in report['checks']:
        lines.append(f"| {row['name']} | {row['status']} | {row['seconds']} | [{row['log']}]({row['log']}) |")
    if report.get('unit_counts'):
        lines += ['', 'Python 测试计数：`' + json.dumps(report['unit_counts'], ensure_ascii=False) + '`']
    if report.get('error'):
        lines += ['', '执行器异常：' + report['error']]
    lines += ['', '## 验证范围', '',
              '使用临时源码及配置副本、空白测试数据、离线规则和模拟接口；复用本机 Python 依赖。',
              '配置副本中的 extraction.provider 固定为 rule；原始配置不变。',
              '不启动网页服务，不验证浏览器交互、真实 ASR/模型质量、生产部署或完整 AI 业务基线。',
              'PASS 仅代表本次列出的现有检查通过；跳过数量单列，不代表全部功能已验收。',
              '中断或超时会标为失败；无法自动清理时会列出临时目录。']
    (directory / '报告.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timeout', type=int, default=600, help='每项检查超时秒数，默认 600')
    parser.add_argument('--worker', choices=[s[0] for s in STAGES], help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.worker:
        return worker(args.worker)
    if args.timeout <= 0:
        parser.error('--timeout 必须大于 0')
    reports = WORKBENCH.parent / 'verification-reports'
    reports.mkdir(exist_ok=True)
    stamp = datetime.now().astimezone().strftime('%Y%m%d-%H%M%S-')
    report_dir = Path(tempfile.mkdtemp(prefix=stamp, dir=reports))
    report = dict(started_at=datetime.now().astimezone().isoformat(timespec='seconds'),
                  source=str(WORKBENCH), python=sys.executable, status='FAIL', checks=[],
                  cleanup='未创建临时副本')
    sandbox = None
    exit_code = 1
    print('报告目录：' + str(report_dir), flush=True)
    try:
        temp_parent = WORKBENCH / '.verify-temp'
        temp_parent.mkdir(exist_ok=True)
        sandbox = Path(tempfile.mkdtemp(prefix='verify-', dir=temp_parent)).resolve()
        report['temporary_directory'] = str(sandbox)
        app_copy = sandbox / 'workbench'
        print('正在创建隔离副本（不复制运行数据和环境密钥）……', flush=True)
        prepare_copy(WORKBENCH, app_copy)
        scratch = sandbox / 'tmp'
        scratch.mkdir()
        env = child_environment(scratch)
        for stage, name in STAGES:
            print('正在执行：' + name, flush=True)
            row = dict(name=name, status='FAIL', log=stage + '.log', seconds=0)
            report['checks'].append(row)
            started = time.monotonic()
            with (report_dir / row['log']).open('w', encoding='utf-8') as log:
                try:
                    result = subprocess.run([sys.executable, '-s', str(app_copy / 'tools' / 'verify_project.py'),
                                             '--worker', stage], cwd=app_copy, env=env,
                                            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                            timeout=args.timeout)
                    row['exit_code'] = result.returncode
                    row['status'] = 'PASS' if result.returncode == 0 else 'FAIL'
                except subprocess.TimeoutExpired:
                    row['status'] = 'TIMEOUT'
                    log.write('\n检查超时；子进程已终止。\n')
                finally:
                    row['seconds'] = round(time.monotonic() - started, 2)
            if stage == 'unit':
                counts = app_copy / 'data' / 'unit-result.json'
                if counts.exists():
                    report['unit_counts'] = json.loads(counts.read_text(encoding='utf-8'))
            print(f"{name}：{row['status']}（{row['seconds']} 秒）", flush=True)
        exit_code = 0 if all(row['status'] == 'PASS' for row in report['checks']) else 1
    except KeyboardInterrupt:
        report['error'] = '用户中断验证，未完成的检查不算通过'
        exit_code = 130
    except Exception as exc:
        report['error'] = str(exc)
        (report_dir / 'runner-error.log').write_text(traceback.format_exc(), encoding='utf-8')
    finally:
        if sandbox is not None:
            try:
                # Only the unique directory created by this invocation is removable.
                if sandbox.parent != (WORKBENCH / '.verify-temp').resolve() or not sandbox.name.startswith('verify-'):
                    raise RuntimeError('临时目录范围校验失败')
                shutil.rmtree(sandbox)
                report['cleanup'] = '已清理'
            except OSError as exc:
                report['cleanup'] = '清理失败，请关闭占用程序后清理：' + str(sandbox)
                report['error'] = str(exc)
                exit_code = 1
        report['status'] = 'PASS' if exit_code == 0 else 'FAIL'
        report['finished_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
        write_report(report_dir, report)
    print('\n总体验证：' + report['status'])
    print('临时副本：' + report['cleanup'])
    print('详细报告：' + str(report_dir / '报告.md'))
    return exit_code


if __name__ == '__main__':
    sys.exit(main())
