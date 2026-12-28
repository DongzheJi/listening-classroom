"""Offline candidate ranking. Only a teacher may approve a suggested reassignment."""

import re
from pathlib import Path

import numpy as np

MODELS = Path(__file__).resolve().parent / "runtime" / "models"


class MiniLM:
    def __init__(self):
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        self.session = ort.InferenceSession(str(MODELS / "minilm.onnx"), options,
                                            providers=["CPUExecutionProvider"])
        words = (MODELS / "vocab.txt").read_text(encoding="utf-8").splitlines()
        self.vocab = {word: index for index, word in enumerate(words)}

    def encode(self, text):
        ids = [101]
        for word in re.findall(r"[a-z0-9]+|[^\w\s]", text.lower()):
            pieces = []
            start = 0
            while start < len(word):
                prefix = "##" if start else ""
                for end in range(min(len(word), start + 100), start, -1):
                    piece = prefix + word[start:end]
                    if piece in self.vocab:
                        pieces.append(self.vocab[piece])
                        start = end
                        break
                else:
                    pieces = [100]
                    break
            ids.extend(pieces)
            if len(ids) >= 255:
                break
        return ids[:255] + [102]

    def embed(self, texts):
        items = [self.encode(text) for text in texts]
        order = sorted(range(len(items)), key=lambda i: len(items[i]))
        result = np.zeros((len(items), 384), dtype=np.float32)
        for offset in range(0, len(order), 8):
            batch = order[offset:offset + 8]
            ids = np.zeros((len(batch), len(items[batch[-1]])), dtype=np.int64)
            for row, index in enumerate(batch):
                ids[row, :len(items[index])] = items[index]
            mask = (ids != 0).astype(np.int64)
            data = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            hidden = self.session.run(None, {x.name: data[x.name] for x in self.session.get_inputs()})[0]
            result[batch] = (hidden * mask[:, :, None]).sum(1) / mask.sum(1)[:, None]
        return result / np.maximum(np.linalg.norm(result, axis=1, keepdims=True), 1e-9)


def suggest(questions, points, heard):
    pending = [item for item in points if item["method"] in {"manual", "review"}]
    if not pending:
        return
    model = MiniLM()
    chunks, owners = [], []
    for item in points:
        words = item["transcript"].split()
        for offset in range(0, min(len(words), 1500), 65):
            chunks.append(" ".join(words[offset:offset + 100]))
            owners.append(item["id"])
            if offset + 100 >= len(words):
                break
    if chunks:
        numbers = [str(n) for item in pending for n in item["nums"]]
        queries = [" ".join([questions[n]["prompt"], *questions[n]["options"]]) for n in numbers]
        scores = model.embed(queries) @ model.embed(chunks).T
        for number, row in zip(numbers, scores):
            best = int(row.argmax())
            if row[best] >= .35 and owners[best] != questions[number]["group"]:
                questions[number]["suggested_group"] = owners[best]

    missing = [item for item in pending if item["start"] is None]
    if not missing or not heard:
        return
    windows = []
    for start in range(0, int(heard[-1][1]), 6):
        text = " ".join(line for a, _, line in heard if start <= a < start + 24)
        if len(text.split()) >= 4:
            windows.append((start, text))
    if not windows:
        return
    vectors = model.embed([text for _, text in windows])
    for item in missing:
        reference = item["transcript"] or " ".join(
            " ".join([questions[str(n)]["prompt"], *questions[str(n)]["options"]]) for n in item["nums"])
        scores = vectors @ model.embed([reference])[0]
        candidates = []
        for index in np.argsort(-scores):
            if scores[index] < .35 or len(candidates) == 3:
                break
            start = windows[index][0]
            if all(abs(start - previous) >= 18 for previous in candidates):
                candidates.append(start)
        item["listen_candidates"] = candidates
