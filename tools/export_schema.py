"""JSON Schema を schema/drawing.schema.json に書き出す(他システム連携・エディタ補完用)。"""
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
from quote.schema import DrawingRecord  # noqa: E402

out = root / "schema" / "drawing.schema.json"
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(DrawingRecord.model_json_schema(), ensure_ascii=False, indent=2), encoding="utf-8")
print("→", out)
