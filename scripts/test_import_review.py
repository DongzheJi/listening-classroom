"""Regression tests for evidence-based imports and the teacher review workflow."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ListeningClassroom"))

import app
from listening import parse_questions
from import_review import reconcile, regroup, transcript_candidates


class ImportReviewTest(unittest.TestCase):
    def test_incomplete_material_requires_teacher_review(self):
        questions, groups = parse_questions("1. A. One B. Two C. Three\n2. A. One C. Three\n3. A. One B. Two C. Three")
        for group in groups:
            group["method"] = "matched"
        for question in questions.values():
            question["answer"] = "A"
        warnings = []
        app.check_import(questions, groups, {1, 2, 3, 4}, warnings)
        self.assertIn("4", warnings[0])
        self.assertEqual([group["method"] for group in groups], ["review", "review", "matched"])

    def test_two_column_page_preserves_question_order(self):
        from pdf_documents import layout_text
        glyphs = [(x + i, y, char) for x, y, line in
                  [(10, 90, "1. One"), (10, 70, "2. Two"), (60, 90, "3. Three"),
                   (60, 70, "4. Four"), (45, 5, "第1页共2页")]
                  for i, char in enumerate(line)]
        self.assertEqual(layout_text(glyphs, 100, 100).splitlines(),
                         ["1. One", "2. Two", "3. Three", "4. Four"])

    def test_spoken_ranges_and_unlabelled_transcript(self):
        questions, groups = parse_questions("Listening\n1. A) Red\n2. A) Blue\n3. A) Green")
        guide = ("[1] The train leaves the station shortly after noon.\n"
                 "[2] All tickets must be bought online before departure.\n\n"
                 "[3] The library will close early for the school holidays.")
        heard = [(2, 6, "The train leaves the station shortly after noon."),
                 (6, 11, "All tickets must be bought online before departure."),
                 (12, 15, "Questions one to two are based on what you just heard."),
                 (16, 19, "Question one. When does the train leave?"),
                 (22, 25, "Question two. Where can tickets be bought?"),
                 (40, 45, "The library will close early for the school holidays."),
                 (46, 49, "Question three is based on the talk you just heard."),
                 (50, 53, "Question three. When will the library close?")]
        points = reconcile(questions, groups, {}, {}, transcript_candidates(guide, None, {1, 2, 3}), heard, 60)
        self.assertEqual([g["nums"] for g in points], [[1, 2], [3]])
        self.assertEqual([g["method"] for g in points], ["matched", "matched"])
        self.assertEqual([questions[str(i)]["group"] for i in range(1, 4)], [1, 1, 3])
        self.assertEqual(questions["1"]["prompt"], "When does the train leave?")
        self.assertEqual({n for group in points for tag in group["evidence"] for n in tag["questions"]}, {1, 2, 3})
        self.assertLessEqual(points[0]["end"], 12)

    def test_unrelated_material_stays_in_review(self):
        questions, groups = parse_questions("Listening\n1. Where is the school?\n2. When does the class start?")
        points = reconcile(questions, groups, {1: "The pilot will land at the airport shortly."}, {}, [],
                           [(0, 8, "Here are several unrelated words from a completely different story.")], 10)
        self.assertTrue(all(g["start"] is None and g["method"] == "manual" and g["review_reason"] for g in points))

    def test_recorded_range_can_correct_provisional_group_numbers(self):
        questions, groups = parse_questions("Listening\n1. A) Red\n2. A) Blue\n3. A) Green")
        first = "The next train to the city leaves at half past five."
        second = "The village library is closed on Monday mornings in winter."
        heard = [(2, 6, first), (7, 10, "Questions one to two are based on the dialogue."),
                 (11, 14, "Question one. When does the train leave?"),
                 (15, 19, "Question two. Where is the train going?"), (24, 29, second),
                 (30, 32, "Question three is based on the talk."),
                 (34, 37, "Question three. When is the library closed?")]
        points = reconcile(questions, groups, {1: first, 2: second}, {}, [], heard, 42)
        self.assertEqual([group["nums"] for group in points], [[1, 2], [3]])
        self.assertEqual([group["transcript"] for group in points], [first, second])

    def test_report_conflict_between_written_and_spoken_ranges(self):
        questions, groups = parse_questions("Listening\n听第1段录音，回答第1至2题\n1. A) Red\n2. A) Blue\n3. A) Green")
        passage = "The train leaves the station shortly after noon today."
        heard = [(3, 8, passage), (9, 12, "Questions one to three are based on the talk.")]
        points = reconcile(questions, groups, {1: passage}, {}, [], heard, 15)
        self.assertEqual(points[0]["nums"], [1, 2])
        self.assertEqual(points[0]["method"], "review")
        self.assertIn("不一致", points[0]["review_reason"])

    def test_group_can_be_changed_without_losing_question_data(self):
        questions, groups = parse_questions("Listening\n1. A) Red\n2. A) Blue\n3. A) Green")
        for group in groups:
            group.update(start=0, end=2, method="matched", transcript="", evidence=[])
        lesson = {"questions": questions, "groups": groups}
        regroup(lesson, 2, 1)
        self.assertEqual([g["nums"] for g in lesson["groups"]], [[1, 2], [3]])
        self.assertEqual(questions["2"]["group"], 1)
        self.assertEqual(questions["2"]["options"], ["A. Blue"])
        regroup(lesson, 2, None)
        created = next(g for g in lesson["groups"] if g["id"] == questions["2"]["group"])
        self.assertIsNone(created["start"])
        self.assertEqual(created["method"], "manual")

    def test_draft_does_not_replace_current_until_published(self):
        with tempfile.TemporaryDirectory() as work, patch.object(app, "DATA", Path(work)), \
                patch.object(app, "OFFLINE_PAGE", Path(work) / "offline.html"):
            first, second = "a" * 32, "b" * 32
            for key in (first, second):
                (app.DATA / key).mkdir()
            original = {"id": first, "warnings": [], "groups": []}
            draft = {"id": second, "warnings": [], "groups": [{"start": 0, "method": "edited"}]}
            app.activate_lesson(app.DATA / first, original)
            app.stage_lesson(app.DATA / second, draft)
            self.assertEqual(app.current_lesson(), first)
            self.assertEqual(app.pending_lesson(), second)
            self.assertTrue(app.load_lesson(second)["draft"])
            app.publish_draft(second)
            self.assertEqual(app.current_lesson(), second)
            self.assertIsNone(app.pending_lesson())
            self.assertFalse((app.DATA / first).exists())


if __name__ == "__main__":
    unittest.main()
