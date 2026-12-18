"""Words bucketed by height on the page, so finding the words near a word — on
its line, or overlapping it — looks only at nearby lines, not the whole page (a
dense scan has thousands of words per page)."""
from collections import defaultdict

# Bucket height in page-normalized units: about a line of body text.
_SIZE = 0.01


def y_center(bbox: list[float]) -> float:
    return (bbox[1] + bbox[3]) / 2


class YBuckets:
    """Indexes into ``boxes`` (normalized ``[x0, y0, x1, y1]``), bucketed by the
    y of each box's centre."""

    def __init__(self, boxes: list[list[float]]):
        self._buckets: dict[int, list[int]] = defaultdict(list)
        for i, b in enumerate(boxes):
            self._buckets[int(y_center(b) / _SIZE)].append(i)

    def near(self, y0: float, y1: float) -> list[int]:
        """Indexes of the boxes whose centre may lie in ``[y0, y1]`` (a superset:
        callers check the exact condition)."""
        out: list[int] = []
        for k in range(int(y0 / _SIZE) - 1, int(y1 / _SIZE) + 2):
            out.extend(self._buckets.get(k, ()))
        return out
