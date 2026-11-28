"""Recover ruled tables from aligned, individually recognized visual cells."""

import re
import numpy as np
from PIL import Image


def reconstruct_tables(regions, image_path):
    ordered = sorted(enumerate(regions), key=lambda pair: (pair[1]["bbox"][1], pair[1]["bbox"][0]))
    rows = []
    for index, region in ordered:
        if region["kind"] != "text":
            continue
        box = region["bbox"]
        center = (box[1] + box[3]) / 2
        if rows and abs(center - rows[-1][0]) < max(8, (box[3] - box[1]) * 0.45):
            rows[-1][1].append((index, region))
        else:
            rows.append((center, [(index, region)]))
    with Image.open(image_path) as image:
        dark = np.asarray(image.convert("L").resize((1000, 1000))) < 150
    replacements = {}
    consumed = set()
    position = 0
    while position < len(rows):
        cells = sorted(rows[position][1], key=lambda pair: pair[1]["bbox"][0])
        width = len(cells)
        if width < 2:
            position += 1
            continue
        run = [cells]
        next_row = position + 1
        while next_row < len(rows):
            following = sorted(rows[next_row][1], key=lambda pair: pair[1]["bbox"][0])
            if len(following) != width or any(abs(a[1]["bbox"][0] - b[1]["bbox"][0]) > 18
                                             for a, b in zip(cells, following)):
                break
            run.append(following)
            next_row += 1
        if len(run) < 3 or not any(re.search(r"\d", cell["text"]) for row in run[1:] for _, cell in row):
            position += 1
            continue
        boxes = [cell["bbox"] for row in run for _, cell in row]
        left, top = min(box[0] for box in boxes), min(box[1] for box in boxes)
        right, bottom = max(box[2] for box in boxes), max(box[3] for box in boxes)
        crop = dark[max(0, int(top)-35):min(1000, int(bottom)+35),
                    max(0, int(left)-35):min(1000, int(right)+100)]
        if not crop.size or np.count_nonzero(crop.mean(axis=1) > 0.7) < 2 or np.count_nonzero(crop.mean(axis=0) > 0.7) < 2:
            position += 1
            continue
        table = [[cell["text"] for _, cell in row] for row in run]
        extra = []
        if position > 0:
            parents = rows[position-1][1]
            if 1 < len(parents) < width and rows[position][0] - rows[position-1][0] < 100:
                for column, (_, cell) in enumerate(cells):
                    center = (cell["bbox"][0] + cell["bbox"][2]) / 2
                    _, parent = min(parents, key=lambda pair: abs(center - (pair[1]["bbox"][0] + pair[1]["bbox"][2]) / 2))
                    table[0][column] = parent["text"] + "/" + table[0][column]
                extra = parents
                top = min(cell["bbox"][1] for _, cell in parents)
        members = [pair for row in run for pair in row] + extra
        first = min(index for index, _ in members)
        consumed.update(index for index, _ in members)
        replacements[first] = {"text": "", "bbox": [left, top, right, bottom], "kind": "table", "rows": table}
        position = next_row
    result = []
    for index, region in enumerate(regions):
        if index in replacements:
            result.append(replacements[index])
        elif index not in consumed:
            result.append(region)
    return result
