"""Run synthetic regressions while refusing every real camera open."""
from pathlib import Path
import json
import sys
import unittest
import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
original_capture = cv2.VideoCapture


def camera_off_capture(source=None, *args, **kwargs):
    if not isinstance(source, (str, Path)) or not Path(source).is_file():
        raise AssertionError('Real camera access is forbidden during preview checks')
    return original_capture(str(source), *args, **kwargs)


cv2.VideoCapture = camera_off_capture
suite = unittest.defaultTestLoader.discover(str(ROOT), pattern='tests_small_mirror*.py')
result = unittest.TextTestRunner(verbosity=1).run(suite)
report = dict(tests=result.testsRun, failures=len(result.failures), errors=len(result.errors),
              skipped=len(result.skipped), successful=result.wasSuccessful(),
              real_camera_access_allowed=False)
(ROOT/'build').mkdir(exist_ok=True)
(ROOT/'build'/'local-test-results.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
print(json.dumps(report))
raise SystemExit(0 if result.wasSuccessful() else 1)
