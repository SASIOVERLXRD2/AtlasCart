import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backend.app as api
from scripts import generate_product_images as generator
from PIL import Image


class ProductImageTest(unittest.TestCase):
    def test_reference_resume_import_and_preserve_merchant_images(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "shop.db"
            with patch.object(api, "DB_PATH", database):
                api.init_db()
            with sqlite3.connect(database) as conn:
                conn.row_factory = sqlite3.Row
                product = dict(conn.execute("SELECT * FROM products WHERE id=1").fetchone())
            manifest = root / "catalog-manifest.json"
            manifest.write_text(json.dumps({"products": [product], "expected_images": 3}), encoding="utf-8")
            jobs = {f"product-001-{angle}.png": {"out": f"product-001-{angle}.png", "prompt": angle}
                    for angle in generator.ANGLES}
            requests = []

            def fake_urlopen(request, **kwargs):
                if isinstance(request, Request):
                    requests.append(json.loads(request.data))
                    return io.BytesIO(b'{"data":[{"url":"https://example.invalid/generated.png"}]}')
                output = io.BytesIO()
                Image.new("RGB", (1024, 1024), (len(requests) * 50, 80, 90)).save(output, "PNG")
                output.seek(0)
                return output

            env = {"QWEN_API_KEY": "offline-test", "QWEN_IMAGE_BASE_URL": "https://example.invalid/v1",
                   "QWEN_IMAGE_MODEL": "qwen-image-3.0-pro"}
            with patch.object(generator, "OUTPUT", root), patch.object(generator, "MANIFEST", manifest), \
                 patch.dict(os.environ, env), patch.object(generator, "urlopen", fake_urlopen), \
                 patch.object(generator.time, "sleep"):
                generator.generate([product], jobs, 1, 8)
                self.assertNotIn("image", requests[0])
                self.assertTrue(requests[1]["image"].startswith("data:image/png;base64,"))
                self.assertEqual(requests[1]["image"], requests[2]["image"])
                generator.generate([product], jobs, 1, 8)
                self.assertEqual(len(requests), 3)
                generator.import_reviewed([product], database, "http://127.0.0.1:8188/api/v1")
                generator.import_reviewed([product], database, "http://127.0.0.1:8188/api/v1")
                with patch.object(api, "DB_PATH", database), sqlite3.connect(database) as conn:
                    conn.row_factory = sqlite3.Row
                    row = conn.execute("SELECT * FROM products WHERE id=1").fetchone()
                    self.assertEqual(api.product_dict(row)["image_origins"], ["ai_generated"] * 3)
                    self.assertEqual(row["version"], product["version"] + 1)
                    conn.execute("UPDATE products SET images='[\"https://example.com/merchant.png\"]' WHERE id=1")
                    conn.commit()
                with self.assertRaisesRegex(ValueError, "preserve"):
                    generator.import_reviewed([product], database, "http://127.0.0.1:8188/api/v1")


if __name__ == "__main__":
    unittest.main()
