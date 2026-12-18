import unittest

from reserve_turn import FINAL, available, chat_template, crossings, forced, states

CFG = {"total_cap": 20000, "window": 16384, "configured_output_max": 700}


class ReservationTests(unittest.TestCase):
    def test_full_output_at_last_usable_turn(self):
        self.assertEqual(available(14857, 2606, **CFG), 700)
        self.assertEqual(available(17479, 2648, **CFG), 0)

    def test_preserve_model_window_guard_and_clip_last_output(self):
        self.assertEqual(available(0, 16384-699, **CFG), 0)
        self.assertEqual(available(16000, 3999, **CFG), 1)

    def test_does_not_duplicate_existing_instruction_or_modify_message(self):
        original = [{"role": "user", "content": "Look up a definition."}]
        one = forced(original)
        self.assertNotIn(FINAL, original[0]["content"])
        self.assertIs(forced(one), one)
        self.assertIn(FINAL, chat_template(one))

    def test_both_minimums_cross_before_final_input_on_same_trace(self):
        rows = [
            {"turn": 7, "observed_completion": True, "available_output_if_forced": 700},
            {"turn": 8, "observed_completion": False, "available_output_if_forced": 0},
        ]
        for minimum in (160, 256):
            self.assertEqual(crossings(rows, minimum, 8)["submit_instead_of_exploring_at_turn"], 7)
        self.assertIsNone(crossings(rows, 701, 8))
        self.assertIsNone(crossings([], 160, 8))

    def test_receipt_mismatch_fails_before_policy_scoring(self):
        r = {"status": "token_cap",
             "turns": [{"input_tokens": 11, "template_input_tokens": 10,
                         "total_tokens": 12, "output_tokens": 1}],
             "transcript": [{"role": "system", "content": "Rules."},
                            {"role": "user", "content": "Initial."},
                            {"role": "assistant", "content": "Read."},
                            {"role": "user", "content": "Result."}]}
        with self.assertRaises(AssertionError):
            states(r, lambda _: 10, CFG)


if __name__ == "__main__":
    unittest.main()
