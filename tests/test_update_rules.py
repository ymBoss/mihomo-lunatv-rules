import importlib.util
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "scripts" / "update_rules.py"
spec = importlib.util.spec_from_file_location("update_rules", MODULE)
update_rules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_rules)


class URLTests(unittest.TestCase):
    def test_rejects_ip_port_credentials_and_bad_urls(self):
        for url in (
            "https://127.0.0.1/api",
            "https://192.0.2.10:8080/api",
            "https://api.example.com:8443/vod",
            "https://user:pass@api.example.com/vod",
            "https://api.example.com/vod?access_token=secret",
            "file:///etc/passwd",
            "https://localhost/api",
        ):
            with self.subTest(url=url):
                self.assertIsNone(update_rules.clean_url(url))

    def test_normalizes_valid_host(self):
        self.assertEqual(
            update_rules.clean_url("HTTPS://API.Example.COM/v1/list?from=tvbox"),
            ("api.example.com", "/v1/list"),
        )

    def test_extracts_only_relevant_config_domains(self):
        config = b'''{
          "sites": [
            {"name": "provider", "api": "https://api.catalog.net/vod"},
            {"name": "not-a-source-link", "homepage": "https://example.org/news"}
          ],
          "parse": ["https://player.resolve.net/?url=..."],
          "logo": "https://images.assets.net/cover.jpg",
          "documentation": "https://docs.example.org/readme"
        }'''
        self.assertEqual(
            set(update_rules.parse_config(config)),
            {
                ("api.catalog.net", "api", "sites[0].api"),
                ("player.resolve.net", "playback", "parse[0]"),
                ("images.assets.net", "image", "logo"),
            },
        )

    def test_user_requested_hosts_are_exact_domain_rules(self):
        exact = {"play.dyttzyv.com", "hshw-dts.videocc.net"}
        self.assertEqual(
            update_rules.format_rule("play.dyttzyv.com", "playback", exact),
            "DOMAIN,play.dyttzyv.com",
        )
        self.assertEqual(
            update_rules.format_rule("hshw-dts.videocc.net", "playback", exact),
            "DOMAIN,hshw-dts.videocc.net",
        )

    def test_text_urls_need_playback_or_api_context(self):
        self.assertEqual(update_rules.parse_config(
            b"general https://unrelated.example/about\nstream https://cdn.media.net/movie.m3u8"
        ), [("cdn.media.net", "playback", "text")])


if __name__ == "__main__":
    unittest.main()
