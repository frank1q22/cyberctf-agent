from __future__ import annotations

import unittest

from frank1q22.dispatcher.ctf.classify import CLASSIFY_MARKER, classify_challenge


class ClassifyTests(unittest.TestCase):
    def test_http_origin_defers_to_web_probe(self) -> None:
        result = classify_challenge("http://challenge.local:8080/")
        self.assertEqual(result.category, "web")
        self.assertIsNone(result.hint)

    def test_bare_domain_is_web(self) -> None:
        self.assertEqual(classify_challenge("challenge.example.com/login").category, "web")

    def test_elf_file_is_pwn(self) -> None:
        result = classify_challenge("/home/kali/workspace/vuln.elf")
        self.assertEqual(result.category, "pwn")
        self.assertTrue(result.hint.startswith(CLASSIFY_MARKER))
        self.assertIn("checksec", result.hint)

    def test_exe_is_reverse(self) -> None:
        self.assertEqual(classify_challenge("crackme.exe").category, "rev")

    def test_pcap_is_forensics(self) -> None:
        self.assertEqual(classify_challenge("capture.pcapng").category, "forensics")

    def test_sage_is_crypto(self) -> None:
        self.assertEqual(classify_challenge("task.sage").category, "crypto")

    def test_crypto_params_text(self) -> None:
        result = classify_challenge("n = 1234567890123456789012345, e = 65537, c = 9999999999")
        self.assertEqual(result.category, "crypto")

    def test_host_port_is_service(self) -> None:
        self.assertEqual(classify_challenge("nc pwn.local 31337").category, "service")
        self.assertEqual(classify_challenge("pwn.local:31337").category, "service")

    def test_unknown_falls_back_to_misc_with_hint(self) -> None:
        result = classify_challenge("some opaque token")
        self.assertEqual(result.category, "misc")
        self.assertTrue(result.hint.startswith(CLASSIFY_MARKER))

    def test_empty_origin(self) -> None:
        self.assertEqual(classify_challenge("").category, "misc")

    def test_multi_file_origin_matches_first_known_extension(self) -> None:
        self.assertEqual(classify_challenge("notes.txt, secret.elf").category, "pwn")


if __name__ == "__main__":
    unittest.main()
