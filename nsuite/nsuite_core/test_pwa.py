import json
from pathlib import Path

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase
from django.urls import reverse
from PIL import Image


class PwaTests(SimpleTestCase):
    def test_worker_and_manifest_are_available_without_login(self):
        response = self.client.get(reverse("service_worker"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/javascript", response["Content-Type"])
        self.assertEqual(response["Cache-Control"], "no-cache")
        self.assertContains(response, "/static/offline.html")
        manifest_path = finders.find("manifest.webmanifest")
        self.assertIsNotNone(manifest_path)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual((manifest["start_url"], manifest["display"]), ("/", "standalone"))
        for size in (192, 512):
            icon_path = finders.find(f"img/nmed-{size}.png")
            self.assertIsNotNone(icon_path)
            with Image.open(icon_path) as image:
                self.assertEqual(image.size, (size, size))
