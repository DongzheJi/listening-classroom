"""Regression checks for exams with separately numbered listening sections."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ListeningClassroom"))

from listening import align, attach_evidence, parse_questions, parse_sectioned_guide
from pdf_documents import UNFORMATTED_SCAN


class ListeningFormatsTest(unittest.TestCase):
    def test_joined_pdf_lines_and_transcript_after_writing(self):
        from listening import parse_guide
        paper = ("1. Where?\nA. Here. B. There. C. Home. 2. When?\n"
                 "A. Now. B. Later. C. Never. 听第3段材料，回答第3至4题。\n"
                 "3. Why?\nA. A B. B C. C 4. Who?\nA. Me B. You C. Us\n第 2 页 共 6 页")
        questions, groups = parse_questions(paper)
        self.assertEqual([g["nums"] for g in groups], [[1], [2], [3, 4]])
        self.assertEqual(questions["2"]["options"][-1], "C. Never.")
        self.assertEqual(questions["4"]["options"][-1], "C. Us")
        guide = ("第一部分 听力\n1-4 ABCB\n第二部分 阅读理解\n1. D\n"
                 "The end. 【听力原文】\nText 1\nW: Go back home. Text 2\nM: Come now.")
        texts, answers, _, _ = parse_guide(guide, {1, 2, 3, 4})
        self.assertEqual(texts, {1: "W: Go back home.", 2: "M: Come now."})
        self.assertEqual(answers[1], "A")

    def test_english_sections_with_restarted_labels_and_scan_annotations(self):
        paper = """Part I Writing (30 minutes)
Part II Listening Comprehension (30 minutes)
Questions 1 to 2 are based on the conversation you have just heard.
1. A)Blue C)Green
B)Red D)Yellow
2. A)In summer B)In winter C)On Monday D)Tomorrow
Question 3 is based on the recording you have just heard.
3. A)English B)History C)Math D)Biology
Part III Reading Comprehension (40 minutes)
4. A)Never include this question
"""
        guide = """Conversation One
W: [1] I painted the front door blue yesterday.
M: My brother is back soon. [2] He always comes to visit us in winter.
1, What color is the door?
A) 蓝色 B) 红色 C) 绿色 D) 黄色
根据对话可知，A项与录音内容相符。
2. When does her brother visit?
A) 夏天 B) 冬天 C) 周一 D) 明天
选项B为正确答案。
Recording One
A school teaches four different subjects.
1. The first lesson is [3] English and it starts at nine in the morning.
3. Which subject is taught first?
因此，正确答案为A。
Part III Reading Comprehension
1. This is not a listening question.
"""
        questions, groups = parse_questions(paper)
        self.assertEqual(list(questions), ["1", "2", "3"])
        self.assertEqual([group["nums"] for group in groups], [[1, 2], [3]])
        self.assertEqual([option[0] for option in questions["1"]["options"]], list("ABCD"))
        texts, answers, notes, evidence, prompts = parse_sectioned_guide(
            guide, bytes([UNFORMATTED_SCAN]) * len(guide), groups
        )
        self.assertEqual(answers, {1: "A", 2: "B", 3: "A"})
        self.assertIn("对话", notes[1])
        self.assertEqual(prompts["3"], "Which subject is taught first?")
        self.assertIn("four different subjects", texts[2])
        self.assertNotIn("not a listening", texts[2])
        self.assertNotIn("[1]", texts[1])
        heard = [(2, 5, "I painted the front door blue yesterday"),
                 (5, 9, "My brother is back soon. He always comes to visit us in winter"),
                 (16, 23, "A school teaches four different subjects. The first lesson is English and it starts at nine in the morning")]
        clips = align(groups, texts, heard, 25)
        attach_evidence(clips, texts, evidence)
        self.assertTrue(all(clip["method"] == "matched" for clip in clips))
        self.assertEqual([tag["questions"] for tag in clips[0]["evidence"]], [[1], [2]])
        tag = clips[1]["evidence"][0]
        self.assertTrue(texts[2][tag["start"]:tag["end"]].startswith("English"))


if __name__ == "__main__":
    unittest.main()
