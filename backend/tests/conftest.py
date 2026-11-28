"""测试共用的环境：独立临时 SQLite 库，先于任何 src 导入生效。"""
import os
import tempfile

_tmpdir = tempfile.mkdtemp(prefix='offline-test-')
os.environ['DATABASE_URL'] = f'sqlite:///{_tmpdir}/test.db'
os.environ['SEED_DEMO'] = 'true'
