"""统一将 工具/、工具/tests/ 与 ../Shared 注入 sys.path，并将测试期间默认写入 work/audit 的计时目录隔离到自动清理的临时目录。"""
import atexit
import shutil
import sys
import tempfile
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TOOLS_DIR = TESTS_DIR.parent
ROOT_DIR = TOOLS_DIR.parent
SHARED_DIR = ROOT_DIR.parent / 'Shared'
for entry in (str(SHARED_DIR), str(TESTS_DIR), str(TOOLS_DIR)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

_PROD_AUDIT = (ROOT_DIR / 'work' / 'audit').resolve()
_TEST_AUDIT = Path(tempfile.mkdtemp(prefix='film-test-audit-'))
atexit.register(shutil.rmtree, _TEST_AUDIT, True)

try:
    import audit_timing as _at
    _orig_init = _at.AuditRun.__init__

    def _isolated_init(self, project, work_id, mode, output_dir, expected_steps=(), run_id=None, child_id=None):
        try:
            if Path(output_dir).resolve() == _PROD_AUDIT:
                output_dir = _TEST_AUDIT
        except OSError:
            pass
        return _orig_init(self, project, work_id, mode, output_dir, expected_steps, run_id, child_id)

    _at.AuditRun.__init__ = _isolated_init
except ImportError:
    pass

_PROD_RENDER_PROFILE = (ROOT_DIR / 'local_config' / 'render-profile.json').resolve()
_TEST_RENDER_PROFILE = _TEST_AUDIT / 'render-profile.json'

try:
    import render_support as _rs
    _orig_load_profile = _rs.load_profile
    _orig_ensure_profile = _rs.ensure_profile

    def _redirect_profile(path):
        try:
            if Path(path).resolve() == _PROD_RENDER_PROFILE:
                return _TEST_RENDER_PROFILE
        except OSError:
            pass
        return path

    def _isolated_load_profile(path):
        return _orig_load_profile(_redirect_profile(path))

    def _isolated_ensure_profile(path, source, start, folder):
        return _orig_ensure_profile(_redirect_profile(path), source, start, folder)

    _rs.load_profile = _isolated_load_profile
    _rs.ensure_profile = _isolated_ensure_profile
except ImportError:
    pass
