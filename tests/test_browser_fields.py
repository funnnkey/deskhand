import unittest

from deskhand import browser


FIELDS = [
    {"index": 0, "tag": "input", "type": "text", "name": "full_name", "id": "name",
     "placeholder": "", "aria": "", "label": "Full name", "visible": True},
    {"index": 1, "tag": "input", "type": "email", "name": "email", "id": "",
     "placeholder": "you@example.com", "aria": "", "label": "Email address", "visible": True},
    {"index": 2, "tag": "input", "type": "tel", "name": "mobile", "id": "",
     "placeholder": "", "aria": "", "label": "Mobile number", "visible": True},
    {"index": 3, "tag": "input", "type": "hidden", "name": "csrf", "id": "",
     "placeholder": "", "aria": "", "label": "", "visible": False},
    {"index": 4, "tag": "textarea", "name": "cover", "id": "",
     "placeholder": "", "aria": "", "label": "Cover letter", "visible": True},
    {"index": 5, "tag": "button", "type": "submit", "name": "", "id": "",
     "placeholder": "", "aria": "", "label": "Submit application", "visible": True},
]

ANSWERS = {
    "full_name": "Test Candidate",
    "email": "test@example.com",
    "phone": "+91 9000000000",
    "city": "",
    "links": {"linkedin": "", "github": ""},
    "cover_note": "A short note.",
}


class FieldMatchTests(unittest.TestCase):
    def test_matches_name_email_phone_and_note(self):
        chosen = browser.match_fields(FIELDS, ANSWERS)
        keys = {key for key, _ in chosen.values()}
        self.assertEqual(keys, {"full_name", "email", "phone", "cover_note"})

    def test_never_fills_hidden_or_submit(self):
        chosen = browser.match_fields(FIELDS, ANSWERS)
        self.assertNotIn(3, chosen)
        self.assertNotIn(5, chosen)

    def test_does_not_fill_the_same_answer_twice(self):
        fields = [
            {"index": 0, "tag": "input", "type": "text", "name": "name", "id": "",
             "placeholder": "", "aria": "", "label": "Name", "visible": True},
            {"index": 1, "tag": "input", "type": "text", "name": "your_name", "id": "",
             "placeholder": "", "aria": "", "label": "Your name", "visible": True},
        ]
        chosen = browser.match_fields(fields, ANSWERS)
        self.assertEqual(len(chosen), 1)

    def test_empty_answer_is_not_filled(self):
        fields = [{"index": 0, "tag": "input", "type": "text", "name": "city", "id": "",
                   "placeholder": "", "aria": "", "label": "City", "visible": True}]
        self.assertEqual(browser.match_fields(fields, ANSWERS), {})

    def test_links_are_read_from_nested_dict(self):
        answers = dict(ANSWERS, links={"linkedin": "https://linkedin.com/in/x", "github": ""})
        fields = [{"index": 0, "tag": "input", "type": "url", "name": "linkedin", "id": "",
                   "placeholder": "", "aria": "", "label": "LinkedIn", "visible": True}]
        chosen = browser.match_fields(fields, answers)
        self.assertEqual(chosen[0], ("links.linkedin", "https://linkedin.com/in/x"))


if __name__ == "__main__":
    unittest.main()
