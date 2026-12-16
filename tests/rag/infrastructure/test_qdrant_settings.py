"""Which Qdrant the settings select, and which settings are refused."""

import unittest

from App.modules.rag.infrastructure.config import qdrant


def resolve(mode="", url="", path="", api_key="", app_env="production"):
    return qdrant.resolve_mode(mode, url=url, path=path, api_key=api_key, app_env=app_env)


class QdrantSettingsTests(unittest.TestCase):
    def test_selected_mode(self):
        for settings, expected in (
            ({"url": "http://qdrant:6333"}, "server"), ({"mode": "server", "url": "https://q.example.com"}, "server"),
            ({"path": "/data/index"}, "local"), ({"mode": "local", "path": "/data/index"}, "local"),
        ):
            with self.subTest(settings=settings):
                self.assertEqual(resolve(**{"api_key": "key", **settings}), expected)

    def test_missing_url_is_never_replaced_by_memory(self):
        for app_env in ("production", "development", "test"):
            for mode in ("", "server"):
                with self.subTest(app_env=app_env, mode=mode), self.assertRaisesRegex(ValueError, "QDRANT_URL is not set"):
                    resolve(mode, app_env=app_env)

    def test_memory_needs_a_development_or_test_environment_and_warns(self):
        for app_env in ("development", "test"):
            with self.subTest(app_env=app_env), self.assertLogs(qdrant.log, "WARNING"):
                self.assertEqual(resolve("memory", app_env=app_env), "memory")
        for app_env in ("production", "", "staging"):
            with self.subTest(app_env=app_env), self.assertRaisesRegex(ValueError, "needs APP_ENV"):
                resolve("memory", app_env=app_env)

    def test_unknown_and_contradictory_settings_are_refused(self):
        for settings in ({"mode": "cloud"}, {"mode": "local"}, {"mode": "local", "url": "http://qdrant:6333"},
                         {"mode": "memory", "url": "http://qdrant:6333", "app_env": "test"},
                         {"mode": "memory", "path": "/data", "app_env": "test"},
                         {"url": "http://qdrant:6333", "path": "/data"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                resolve(**settings)

    def test_invalid_urls_and_keys_are_refused_without_repeating_them(self):
        for settings in ({"url": "qdrant:6333"}, {"url": "ftp://secret:6333"}, {"url": "http://"}, {"url": "http://secret:port"},
                         {"url": "http://secret:99999"}, {"url": "http://user:secret@qdrant:6333"},
                         {"url": "http://qdrant:6333?api_key=secret"}, {"url": " http://secret:6333"},
                         {"url": "http://qdrant:6333", "api_key": "secret key"}, {"url": "http://qdrant:6333", "api_key": "secret\n"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError) as caught:
                resolve(**settings)
            self.assertNotIn("secret", str(caught.exception))

    def test_risky_remote_connections_are_reported(self):
        for settings in ({"url": "https://q.example.com"}, {"url": "http://q.example.com", "api_key": "key"}):
            with self.subTest(settings=settings), self.assertLogs(qdrant.log, "WARNING"):
                resolve(**settings)
        for url in ("http://qdrant:6333", "http://127.0.0.1:6333", "http://[::1]:6333"):
            with self.subTest(url=url), self.assertNoLogs(qdrant.log):
                resolve(url=url)


if __name__ == "__main__":
    unittest.main()
