import unittest

from telaina.phone import digits, mask, parse_urc


class UrcTest(unittest.TestCase):
    def test_ring_with_the_callers_number(self):
        text = '\r\nRING\r\n\r\n+CLIP: "+48000000200",145,,,,0\r\n'
        self.assertEqual(parse_urc(text), (True, "+48000000200", False))

    def test_number_without_quotes_as_this_modem_sends_it(self):
        self.assertEqual(parse_urc("\r\nRING\r\n\r\n+CLIP: +48000000200\r\n"), (True, "+48000000200", False))
        self.assertEqual(parse_urc("\r\nRING\r\n\r\n+CLIP: \r\n"), (True, "", False))

    def test_ring_with_a_hidden_number(self):
        self.assertEqual(parse_urc('\r\nRING\r\n\r\n+CLIP: "",128,,,,0\r\n'), (True, "", False))
        self.assertEqual(parse_urc("\r\nRING\r\n"), (True, None, False))

    def test_other_codes_are_not_a_ring(self):
        for text in ("", "\r\n+SMS FULL\r\n", "\r\nVOICE CALL: BEGIN\r\n", "\r\n+CRING: VOICE\r\n", "RINGING"):
            self.assertFalse(parse_urc(text)[0], text)

    def test_the_end_of_a_call(self):
        for text in ("\r\nNO CARRIER\r\n", "\r\nVOICE CALL: END: 000040\r\n", "\r\nMISSED_CALL: 02:19PM +48000000200\r\n"):
            self.assertTrue(parse_urc(text)[2], text)


class NumberTest(unittest.TestCase):
    def test_numbers_are_compared_by_their_last_nine_digits(self):
        self.assertEqual(digits("+48 000 000 200"), "000000200")
        self.assertEqual(digits("0048000000200"), digits("000-000-200"))
        self.assertEqual(digits(""), "")

    def test_the_log_shows_only_the_end_of_a_number(self):
        self.assertEqual(mask("+48000000200"), "…200")
        self.assertEqual(mask(""), "hidden number")


if __name__ == "__main__":
    unittest.main()
