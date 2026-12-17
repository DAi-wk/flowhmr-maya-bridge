"""Isolated FlowHMR runtime helper. Never imports OpenCV into Maya."""
import base64
import json
from pathlib import Path
import sys


def offset(job, count, total):
    if total == count:
        return 0
    first, last = job.get("track_range") or (0, count - 1)
    if first < 0 or last >= total or last - first + 1 != count:
        raise ValueError("Cannot align track_range")
    return first


def main():
    import cv2
    folder = Path(sys.argv[1])
    count = int(sys.argv[2])
    job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
    path = folder / "input" / "input_30fps.mp4"
    if not path.is_file():
        path = folder / ("input" + job.get("ext", ".mp4"))
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened() or abs(cap.get(cv2.CAP_PROP_FPS)-float(sys.argv[3])) > .1:
        raise ValueError("Video unavailable or frame rate mismatch")
    start = offset(job, count, round(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    position = 0
    for line in sys.stdin:
        frame = int(line)
        target = start + frame
        if target != position:
            if position < target < position + 16:
                for _ in range(target-position):
                    if not cap.grab():
                        raise ValueError("Cannot advance video")
            elif not cap.set(cv2.CAP_PROP_POS_FRAMES, target):
                raise ValueError("Cannot seek video")
        ok, image = cap.read()
        if not ok:
            raise ValueError("Cannot read video")
        position = target + 1
        h,w = image.shape[:2]
        scale = min(640/w, 480/h, 1)
        image = cv2.resize(image, (round(w*scale),round(h*scale)), interpolation=cv2.INTER_AREA)
        data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 87])[1]
        print(frame, target, base64.b64encode(data).decode("ascii"), flush=True)


if __name__ == "__main__":
    main()
