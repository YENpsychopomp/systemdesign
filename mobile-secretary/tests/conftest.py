"""測試設定：用暫存資料夾當資料庫，開模擬模式，不會碰到真的 iAI／LINE／Google。"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="ms-test-")
os.environ["MOCK"] = "1"
os.environ["LINE_CHANNEL_TOKEN"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
