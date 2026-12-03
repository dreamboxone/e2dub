# E2Dub - live AI dubbing and subtitle translation for Enigma2.
# Copyright (c) 2026 Routekernel. All rights reserved.
"""A network block must not be reported as an API key problem.

A viewer sent 30 minutes of log: 56 connection attempts, three different key
profiles, both output modes, every one refused with HTTP 403.  The body was
Google's HTML edge page, not the Live API's JSON error, so the request never
reached Gemini at all - the exit IP of their VPN was blocked.  The plugin said
only "Gemini connection rejected", and the obvious reading of that is a bad key,
so the evening went into replacing a key that worked.

The subtitle helper made this worse than the audio helper: it discarded any
non-JSON body outright, so subtitle-mode logs carried no evidence whatsoever.
"""
import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(__file__))

# The page Google's edge actually served, reproduced from the viewer's log.
GOOGLE_EDGE_403 = (
    "<!DOCTYPE html>\n<html lang=en>\n<meta charset=utf-8>\n"
    "<title>Error 403 (Forbidden)!!1</title>\n"
    "<style>*{margin:0;padding:0}html,code{font:15px/22px arial,sans-serif}"
    "body{margin:7% auto 0;max-width:390px;min-height:180px}</style>\n"
    "<a href=//www.google.com/><span id=logo aria-label=Google></span></a>\n"
    "<p><b>403.</b> <ins>That’s an error.</ins>\n"
    "<p>Your client does not have permission to get URL <code>"
    "/ws/google.ai.generativelanguage.v1beta.GenerativeService."
    "BidiGenerateContent?key=AIzaSecretKeyValue</code> from this server. "
    "<ins>That’s all we know.</ins>\n"
)

# What the API itself answers when the key really is the problem.
API_DENIED_403 = (
    '{"error":{"code":403,"status":"PERMISSION_DENIED",'
    '"message":"Requests to this API are blocked."}}'
)


def load(name, alias):
    path = os.path.join(ROOT, "src", "E2Dub", name)
    spec = importlib.util.spec_from_file_location(alias, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HELPERS = (
    ("audio", load("e2dub_audio_helper.py", "edge_audio_helper")),
    ("subtitle", load("e2dub_subtitle_helper.py", "edge_subtitle_helper")),
)


class BodyEvidenceTests(unittest.TestCase):
    """Both helpers must keep the one sentence that names the cause."""

    def test_the_edge_page_survives_as_a_readable_snippet(self):
        for label, helper in HELPERS:
            detail = helper.parse_http_error_body(GOOGLE_EDGE_403)
            self.assertTrue(detail, "%s: the only evidence was discarded"
                            % label)
            self.assertIn("does not have permission to get URL", detail,
                          "%s: the decisive sentence was lost" % label)

    def test_inline_css_does_not_crowd_out_the_message(self):
        """The page carries its stylesheet inline, ahead of the sentence."""
        for label, helper in HELPERS:
            detail = helper.parse_http_error_body(GOOGLE_EDGE_403)
            self.assertNotIn("font:15px", detail,
                             "%s: CSS filled the snippet" % label)

    def test_a_real_api_error_still_reports_its_documented_fields(self):
        for label, helper in HELPERS:
            detail = helper.parse_http_error_body(API_DENIED_403)
            self.assertIn("code=403", detail, label)
            self.assertIn("PERMISSION_DENIED", detail, label)
            self.assertNotIn("unparsed_body", detail, label)


class ClassificationTests(unittest.TestCase):
    def test_the_edge_page_is_classified_as_a_network_block(self):
        for label, helper in HELPERS:
            detail = helper.parse_http_error_body(GOOGLE_EDGE_403)
            self.assertEqual(
                helper.upgrade_rejection_kind(403, detail), "edge_block", label)

    def test_a_genuine_api_denial_is_never_blamed_on_the_network(self):
        """Telling this user to change VPN would send them the wrong way."""
        for label, helper in HELPERS:
            detail = helper.parse_http_error_body(API_DENIED_403)
            self.assertEqual(
                helper.upgrade_rejection_kind(403, detail), "", label)

    def test_a_403_with_no_readable_body_is_not_guessed_at(self):
        """No evidence means no diagnosis, not a confident wrong one."""
        for label, helper in HELPERS:
            self.assertEqual(helper.upgrade_rejection_kind(403, ""), "", label)

    def test_other_statuses_are_left_alone(self):
        for label, helper in HELPERS:
            self.assertEqual(
                helper.upgrade_rejection_kind(429, "unparsed_body=busy"),
                "", label)

    def test_the_upgrade_error_carries_the_classification(self):
        for label, helper in HELPERS:
            error = helper.WebSocketUpgradeError(403, "HTTP/1.1 403 Forbidden",
                                                 "edge_block")
            self.assertEqual(getattr(error, "error_kind", ""), "edge_block",
                             label)
            # The existing message is what the log and the substring fallback
            # both read; it must not change shape.
            self.assertIn("WebSocket upgrade rejected", str(error), label)

    def test_the_default_classification_is_empty(self):
        for label, helper in HELPERS:
            error = helper.WebSocketUpgradeError(403, "HTTP/1.1 403 Forbidden")
            self.assertEqual(getattr(error, "error_kind", ""), "", label)


class SecretTests(unittest.TestCase):
    def test_the_key_in_the_refused_url_is_not_logged(self):
        """The edge page quotes the request URL back, key included."""
        for label, helper in HELPERS:
            detail = helper.parse_http_error_body(GOOGLE_EDGE_403)
            self.assertNotIn("AIzaSecretKeyValue", detail, label)


class ReportingTests(unittest.TestCase):
    def test_the_explanation_is_logged_once_not_on_every_retry(self):
        """It retries every 30 s for as long as the viewer leaves it running."""
        for label, helper in HELPERS:
            lines = []
            original_log = helper.log
            original_flag = helper.EDGE_BLOCK_REPORTED[0]
            helper.log = lines.append
            helper.EDGE_BLOCK_REPORTED[0] = False
            try:
                for _ in range(20):
                    helper.report_edge_block()
            finally:
                helper.log = original_log
                helper.EDGE_BLOCK_REPORTED[0] = original_flag
            self.assertEqual(len(lines), 1, label)
            message = lines[0].lower()
            self.assertIn("api key is not the cause", message, label)
            self.assertIn("vpn", message, label)


class StatusTextTests(unittest.TestCase):
    """The one line the viewer actually reads on screen."""

    def _status(self):
        import types

        path = os.path.join(ROOT, "src", "E2Dub", "plugin.py")
        with open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        start = source.index("    def _connection_status_text(self, detail")
        end = source.index("\n    def ", start + 1)
        body = source[start:end].replace("\n    ", "\n")[4:]
        namespace = {}
        exec(compile(body, "plugin_status", "exec"), namespace)
        function = namespace["_connection_status_text"]
        return lambda *args: function(types.SimpleNamespace(), *args)

    def test_a_network_block_names_the_network_not_the_key(self):
        status = self._status()
        text = status("WebSocket upgrade rejected (HTTP/1.1 403 Forbidden)",
                      "edge_block")
        self.assertNotIn("Key", text)
        self.assertIn("VPN", text)

    def test_the_body_alone_is_enough_when_no_error_type_reaches_the_ui(self):
        """_enter_audio_fallback only ever receives the detail string."""
        status = self._status()
        detail = ("WebSocket upgrade rejected (HTTP/1.1 403 Forbidden: "
                  "unparsed_body=403. That’s an error. Your client does "
                  "not have permission to get URL /ws/google.ai...)")
        self.assertIn("VPN", status(detail))

    def test_a_real_key_denial_still_points_at_the_key(self):
        status = self._status()
        text = status("WebSocket upgrade rejected (HTTP/1.1 403 Forbidden: "
                      "code=403, status=PERMISSION_DENIED)")
        self.assertIn("Key", text)
        self.assertNotIn("VPN", text)

    def test_quota_and_dns_verdicts_are_unchanged(self):
        status = self._status()
        self.assertIn("quota", status("code=429, status=RESOURCE_EXHAUSTED"))
        self.assertIn("Internet",
                      status("[Errno -3] Temporary failure in name resolution"))
        self.assertIn("Reconnecting", status("Connection ended"))

    def test_the_message_fits_the_status_widget(self):
        """790 px at font 26 holds about 48 characters on one line."""
        status = self._status()
        self.assertLessEqual(len(status("x", "edge_block")), 48)

    def test_the_whole_path_from_http_body_to_the_screen(self):
        """One test for the chain the viewer's failure actually travelled."""
        status = self._status()
        for label, helper in HELPERS:
            body_detail = helper.parse_http_error_body(GOOGLE_EDGE_403)
            kind = helper.upgrade_rejection_kind(403, body_detail)
            error = helper.WebSocketUpgradeError(
                403, "HTTP/1.1 403 Forbidden: %s" % body_detail, kind)
            # What the retry loop publishes and the GUI reads back.
            detail = helper.sanitize_detail(error)
            self.assertNotIn("AIzaSecretKeyValue", detail, label)
            self.assertEqual(status(detail, kind),
                             "Gemini blocked by network - change VPN.", label)


if __name__ == "__main__":
    unittest.main()
