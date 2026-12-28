"""logy služieb do /var/log/pgbrdashboard (service_log) — fail open, bez
duplicitných handlerov, po rotácii (premenovanie) zápis do nového súboru."""
import io
import logging
import os
import subprocess
import sys

import pytest
from conftest import APP_DIR


@pytest.fixture
def svc(env):
    import service_log
    return service_log


@pytest.fixture
def logger(request):
    """Čerstvý logger so 'stderr' handlerom (StringIO) — ako journal v službe."""
    lg = logging.getLogger(f'test_service_log.{request.node.name}')
    lg.setLevel(logging.INFO)
    lg.propagate = False
    stream = io.StringIO()
    lg.addHandler(logging.StreamHandler(stream))
    yield lg, stream
    for h in list(lg.handlers):
        lg.removeHandler(h)
        if isinstance(h, logging.FileHandler):
            h.close()


def _read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def test_writable_dir_writes_file_and_keeps_journal(svc, logger, tmp_path):
    lg, stream = logger
    h = svc.attach(lg, 'app.log', str(tmp_path))
    assert h is not None
    lg.info("[BACKUP] prod-pg01 full")
    h.flush()
    line = _read(tmp_path / 'app.log')
    assert ' INFO [BACKUP] prod-pg01 full' in line
    assert line[:4].isdigit()           # časová pečiatka na začiatku riadku
    assert '[BACKUP] prod-pg01 full' in stream.getvalue()   # journal ostáva


def test_env_var_sets_dir(svc, logger, tmp_path, monkeypatch):
    lg, _ = logger
    monkeypatch.setenv('PBR_SERVICE_LOG_DIR', str(tmp_path))
    assert svc.attach(lg, 'x.log') is not None
    assert (tmp_path / 'x.log').exists()


def test_missing_dir_fails_open(svc, logger, tmp_path):
    lg, stream = logger
    missing = str(tmp_path / 'neexistuje')
    assert svc.attach(lg, 'app.log', missing) is None
    assert svc.attach(lg, 'app.log', missing) is None
    assert not any(isinstance(h, logging.FileHandler) for h in lg.handlers)
    assert not os.path.exists(missing)              # adresár nevytvára (to robí systemd)
    assert stream.getvalue().count('logy len v journale') == 1     # jedno varovanie


def test_open_failure_fails_open(svc, logger, tmp_path):
    lg, stream = logger
    (tmp_path / 'app.log').mkdir()                  # open() zlyhá aj pod rootom
    assert svc.attach(lg, 'app.log', str(tmp_path)) is None
    assert not any(isinstance(h, logging.FileHandler) for h in lg.handlers)
    assert 'logy len v journale' in stream.getvalue()


@pytest.mark.skipif(os.name == 'nt' or os.geteuid() == 0, reason="práva adresára (root ich obíde)")
def test_unwritable_dir_fails_open(svc, logger, tmp_path):
    lg, stream = logger
    d = tmp_path / 'ro'
    d.mkdir()
    d.chmod(0o500)
    try:
        assert svc.attach(lg, 'app.log', str(d)) is None
    finally:
        d.chmod(0o700)
    assert not any(isinstance(h, logging.FileHandler) for h in lg.handlers)
    assert 'logy len v journale' in stream.getvalue()


def test_repeated_attach_single_handler(svc, logger, tmp_path):
    lg, _ = logger
    h1 = svc.attach(lg, 'app.log', str(tmp_path))
    h2 = svc.attach(lg, 'app.log', str(tmp_path))
    assert h1 is h2
    assert sum(isinstance(h, logging.FileHandler) for h in lg.handlers) == 1
    lg.info("raz")
    h1.flush()
    assert _read(tmp_path / 'app.log').count('raz') == 1


@pytest.mark.skipif(os.name == 'nt', reason="Windows nepremenuje otvorený súbor")
def test_rotation_rename_reopens(svc, logger, tmp_path):
    lg, _ = logger
    h = svc.attach(lg, 'app.log', str(tmp_path))
    lg.info("pred rotaciou")
    os.rename(tmp_path / 'app.log', tmp_path / 'app.log.1')    # ako logrotate
    lg.info("po rotacii")
    h.flush()
    assert 'pred rotaciou' in _read(tmp_path / 'app.log.1')
    new = _read(tmp_path / 'app.log')
    assert 'po rotacii' in new and 'pred rotaciou' not in new


def test_web_keeps_flask_stderr_handler(app_module, env):
    """Flask pridá svoj stderr handler (journal), len keď logger 'app' ešte
    žiadny nemá — súbor sa musí pridať až po ňom. V pytest má root logger
    handler (caplog), preto vlastný proces bez neho."""
    code = ("import logging, app, audit\n"
            "from flask.logging import default_handler as d\n"
            "hs = app.app.logger.handlers\n"
            "f = [h for h in hs if isinstance(h, logging.FileHandler)]\n"
            "print(d in hs, len(f), f[0] in audit.log.handlers)\n")
    r = subprocess.run([sys.executable, '-c', code], cwd=APP_DIR, capture_output=True, text=True,
                       timeout=60, check=False)
    assert r.stdout.split() == ['True', '1', 'True'], r.stderr


def test_web_logger_writes_app_log(app_module, env):
    import audit
    lg = app_module.app.logger
    files = [h for h in lg.handlers if isinstance(h, logging.FileHandler)]
    assert len(files) == 1
    assert files[0] in audit.log.handlers           # AUDIT do toho istého súboru
    lg.info("web-test-riadok")
    files[0].flush()
    assert 'web-test-riadok' in _read(env / 'svclog' / 'app.log')


def test_scheduler_setup_logging_writes_scheduler_log(app_module, tmp_path, monkeypatch):
    import scheduler_service
    monkeypatch.setenv('PBR_SERVICE_LOG_DIR', str(tmp_path))
    lg = scheduler_service.log
    saved = (list(lg.handlers), lg.propagate)
    try:
        scheduler_service._setup_logging()
        lg.info("[SCHEDULER] test")
        for h in lg.handlers:
            h.flush()
        assert '[SCHEDULER] test' in _read(tmp_path / 'scheduler.log')
        assert any(isinstance(h, logging.StreamHandler) and getattr(h, 'stream', None) is sys.stderr
                   for h in lg.handlers)            # journal ostáva
    finally:
        import audit
        for target in (lg, audit.log):
            for h in list(target.handlers):
                if isinstance(h, logging.FileHandler) and h.baseFilename.startswith(str(tmp_path)):
                    target.removeHandler(h)
                    h.close()
        lg.handlers[:] = saved[0]
        lg.propagate = saved[1]
