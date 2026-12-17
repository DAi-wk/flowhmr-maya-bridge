"""Local FlowHMR worker. One engine, per-photo jobs and batched SAM inference."""
from pathlib import Path
import json
import os
import runpy
import sys
import threading


def notify(key, state, value=0):
    print("\nBRIDGE:" + json.dumps([key, state, value]), flush=True)


def still_tokens(extract, video, **args):
    # Only called for the worker's own 30-frame still. Keep the temporal solver
    # and contact correction at full length. FlowHMR uses an exclusive upper bound.
    if (args.get("start_frame", 0) != 0 or args.get("max_frames") != 30
            or args.get("masks") is not None or args.get("use_mask")
            or args.get("sam_hand_stride", 1) != 1):
        return extract(video, **args)
    outputs = ("hand_boxes_out", "observations_out")
    chunks = {k: [] for k in outputs if args.get(k) is not None}
    rows = []
    import torch
    for i in (3, 9, 15, 21, 27):
        options = dict(args, start_frame=i, max_frames=i+1)
        if args.get("progress_cb"):
            def progress(stage, count, total, message):
                args["progress_cb"](stage, i-3+6*count, 30, message)
            options["progress_cb"] = progress
        for k in chunks:
            options[k] = []
        one = extract(video, **options)
        if tuple(one.shape) != (1, 3072):
            return extract(video, **args)
        for key in chunks:
            chunks[key].extend(options[key] * 6)
        rows.append(one.repeat(6, 1))
    for key in chunks:
        args[key].extend(chunks[key])
    return torch.cat(rows)


def start():
    from flowhmr.runtime_environments import RUNTIME
    RUNTIME.configure_process()
    sys.argv = ["server.py", "--host", "127.0.0.1"]
    api = runpy.run_path("tools/web/server.py", run_name="flowhmr_web_server")["main"].__globals__
    api["ARGS"] = api["parse_args"]()
    api["INSPECTION"] = api["PreviewInspection"]()
    client = api["app"].test_client()
    client.environ_base["HTTP_HOST"] = "127.0.0.1:60559"
    return api, client


def prepare(folder, client):
    import cv2
    import numpy as np

    image = cv2.imdecode(np.fromfile(str(folder / "input.png"), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("無法解碼照片")
    h, w = image.shape[:2]
    width, height = max(2, w // 2 * 2), max(2, h // 2 * 2)
    movie = folder / "photo.mp4"
    writer = cv2.VideoWriter(str(movie), cv2.VideoWriter_fourcc(*"mp4v"), 30., (width, height))
    if not writer.isOpened():
        raise RuntimeError("無法建立暫存影片")
    try:
        for _ in range(30):
            writer.write(image[:height, :width])
    finally:
        writer.release()
    with movie.open("rb") as video:
        reply = client.post("/api/upload", data={"video": video, "selection_policy": "automatic", "sam_chunk_size": "1"})
    task = reply.get_json(silent=True) or {}
    if not task.get("job_id"):
        raise RuntimeError(task.get("error") or "FlowHMR 未接受照片，請檢查本機版本")
    return task["job_id"]


def save_result(folder, client, job_id):
    url = "/api/jobs/" + job_id
    result = client.get(url + "/pmx-motion")
    if result.status_code != 200:
        raise RuntimeError("未取得單人姿勢，請換一張照片")
    meta = json.loads(result.headers["X-FlowHMR-PMX-Motion"])
    (folder / "motion.bin").write_bytes(result.data)
    (folder / "meta.json").write_text(json.dumps(meta, allow_nan=False), encoding="utf-8")


def warm_up(api):
    """Avoid competing with Maya on hosts short of RAM or GPU memory."""
    import psutil
    if psutil.virtual_memory().available < 13 * 1024**3:
        return False
    import torch
    if not torch.cuda.is_available() or torch.cuda.mem_get_info()[0] < 6 * 1024**3:
        return False
    from flowhmr.core.bodymodels.smplh_data import validated_smplh_reference
    reference, _ = validated_smplh_reference(None)
    args = api["ARGS"]
    paths = api["checked_model_paths"](args, reference)
    engine = api["load_engine"](args, reference, paths, sam_backend="gpu")
    engine.release_stage()
    api["ENGINE"] = engine
    return True


def batch_limit(ram, vram):
    """GiB available after loading the shared model. Leave room for Maya."""
    for count, minimum_ram, minimum_vram in ((4, 6, 5), (3, 4.5, 4), (2, 3, 2.5)):
        if ram >= minimum_ram and vram >= minimum_vram:
            return count
    return 1


def capacity():
    try:
        import psutil
        import torch
        if not torch.cuda.is_available():
            return 1
        ram = psutil.virtual_memory().available / 1024**3
        reusable = torch.cuda.memory_reserved() - torch.cuda.memory_allocated()
        free = (torch.cuda.mem_get_info()[0] + reusable) / 1024**3
        return batch_limit(ram, free)
    except Exception:
        return 1


class Task:
    """Yield at the SAM boundary. Only one thread ever uses the engine at a time."""
    def __init__(self, worker, request):
        self.worker = worker
        self.key, path, self.fast = request
        self.folder = Path(path)
        self.jobs = self.folder / "jobs"
        self.paused = threading.Event()
        self.resume = threading.Event()
        self.thread = threading.Thread(target=self.solve, daemon=True)
        self.ready = False
        self.progress = -1
        self.job_id = None
        self.rows = []
        self.error = None
        self.capture = None
        self.repeat = 6 if self.fast else 1

    def activate(self):
        # The server uses a process-wide root, including when persisting progress.
        self.worker.current = self
        self.worker.api["ARGS"].work_dir = str(self.jobs)

    def advance(self):
        self.activate()
        self.paused.clear()
        if self.ready:
            self.resume.set()
        else:
            self.thread.start()
        self.paused.wait()
        if not self.ready:
            self.thread.join()
        return self.ready

    def solve(self):
        api, client = self.worker.api, self.worker.client
        try:
            self.jobs.mkdir()
            notify(self.key, "running")
            self.job_id = prepare(self.folder, client)
            queued = api["JOB_QUEUE"].get_nowait()
            try:
                if queued != self.job_id:
                    raise RuntimeError("照片任務編號不符")
                api["run_job"](self.job_id)
                save_result(self.folder, client, self.job_id)
            finally:
                api["JOB_QUEUE"].task_done()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self.error = str(exc)[-800:] or type(exc).__name__
        finally:
            try:
                if self.capture is not None:
                    self.capture.release()
                if self.job_id:
                    with api["JOBS_LOCK"]:
                        api["JOBS"].pop(self.job_id, None)
                if api["ENGINE"] is not None:
                    api["ENGINE"].release_stage()
            except Exception as exc:
                self.error = self.error or str(exc) or "FlowHMR 無法釋放模型"
            finally:
                self.ready = False
                self.paused.set()
            notify(self.key, "error" if self.error else "done", self.error or 0)

    def collect(self, original, video, kw):
        if (kw.get("start_frame", 0) != 0 or kw.get("max_frames") != 30
                or kw.get("masks") is not None or kw.get("use_mask")
                or kw.get("sam_hand_stride", 1) != 1 or kw.get("_hand_boxes_only")):
            return original(video, **kw)
        import cv2
        import torch
        if self.worker.limit == 1 or capacity() == 1:
            return still_tokens(original, video, **kw) if self.fast else original(video, **kw)
        self.capture = cv2.VideoCapture(str(video))
        self.kw = kw
        self.ready = True
        self.paused.set()
        self.resume.wait()
        if self.error:
            raise RuntimeError(self.error)
        return torch.cat(self.rows, dim=0).repeat_interleave(self.repeat, dim=0)

    def read(self, sample):
        import cv2
        i = sample * self.repeat + self.repeat // 2
        skip = (self.repeat - 1) if sample else self.repeat // 2
        for _ in range(skip):
            if not self.capture.grab():
                raise ValueError("照片影格不足")
        ok, bgr = self.capture.read()
        if not ok:
            raise ValueError("無法擷取照片影格")
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), self.kw["bbox_xyxy"][i], self.kw["K_all"][i]

    def accept(self, tokens, boxes, observations, index):
        self.rows.append(tokens[index:index+1].clone())
        if self.kw.get("hand_boxes_out") is not None:
            self.kw["hand_boxes_out"].extend([boxes[index:index+1]] * self.repeat)
        if self.kw.get("observations_out") is not None:
            obs = {k: v[index:index+1] for k, v in observations.items()}
            self.kw["observations_out"].extend([obs] * self.repeat)
        if self.kw.get("progress_cb"):
            self.activate()
            self.kw["progress_cb"]("sam", len(self.rows)*self.repeat, 30, "sam: running")


class Worker:
    def __init__(self, api, client):
        self.api, self.client = api, client
        self.current = None
        self.limit = 4
        self.last_batch = None
        self.inbox = []
        self.pending = b""

    def receive(self, wait):
        # QProcess uses a Windows pipe. During inference only read bytes already
        # available. A concurrent blocking stdin reader can stall DLL loading.

        import ctypes
        import msvcrt
        fd = sys.stdin.fileno()
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
        while not self.inbox:
            if not wait:
                count = ctypes.c_ulong()
                ok = ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(count), None)
                if not ok or not count.value:
                    return None
            raw = os.read(fd, 8192)
            if not raw:
                return None
            lines = (self.pending + raw).split(b"\n")
            self.pending = lines.pop()
            for line in lines:
                self.inbox.append(json.loads(line))
        return self.inbox.pop(0)

    def install(self):
        api = self.api
        get_engine = api["get_engine"]
        persist = api["_persist_job_locked"]

        def report(job):
            persist(job)
            task = self.current
            if task and task.job_id == job["id"]:
                pct = min(99, int(job.get("progress") or 0))
                if pct > task.progress:
                    notify(task.key, "progress", pct)
                    task.progress = pct

        def engine(*args, **kwargs):
            obj = get_engine(*args, **kwargs)
            ex = obj.sam_extractor
            if (type(ex).__name__ == "Sam3DTokenExtractor" and hasattr(ex, "extract_frames")
                    and hasattr(obj, "_activate_stage") and not getattr(ex, "_bridge_hook", False)):
                original = ex.extract_video_tokens
                ex.extract_video_tokens = lambda video, **kw: self.current.collect(original, video, kw)
                ex._bridge_hook = True
            return obj
        api["get_engine"] = engine
        api["_persist_job_locked"] = report

    def infer(self, tasks, frames):
        import torch
        import numpy as np
        images, boxes, cameras = zip(*frames)
        hands, obs = [], []
        engine = self.api["ENGINE"]
        from flowhmr.pipeline.v2m_inference import StageName
        engine._activate_stage(StageName.FEATURE_EXTRACT)
        tokens = engine.sam_extractor.extract_frames(
            list(images), torch.stack(boxes), torch.stack(cameras),
            frame_batch_size=len(images),
            hand_boxes_out=hands if any(t.kw.get("hand_boxes_out") is not None for t in tasks) else None,
            observations_out=obs if any(t.kw.get("observations_out") is not None for t in tasks) else None,
        )
        if (tuple(tokens.shape) != (len(tasks), 3072)
                or (hands and sum(len(row) for row in hands) != len(tasks))
                or (obs and (len(obs) != 1 or any(len(v) != len(tasks) for v in obs[0].values())))):
            raise ValueError("批次特徵筆數不符")
        return tokens, np.concatenate(hands) if hands else None, obs[0] if obs else None

    def batch(self, tasks, frames):
        counts = len(frames), len(set(tasks))
        if counts != self.last_batch:
            self.last_batch = counts
            print("SAM batch", counts[0], "cards", counts[1], flush=True)
        # The temporal solver always receives one independent (30, 3072) sequence.
        try:
            result = self.infer(tasks, frames)
        except Exception as exc:
            if len(tasks) == 1:
                tasks[0].error = str(exc) or type(exc).__name__
                return
            self.limit = 1
        else:
            for i, task in enumerate(tasks):
                if task.error:
                    continue
                try:
                    task.accept(*result, i)
                except Exception as exc:
                    task.error = str(exc) or type(exc).__name__
            return
        import torch
        torch.cuda.empty_cache()
        for task, frame in zip(tasks, frames):
            if not task.error:
                self.batch([task], [frame])

    def step(self, tasks, size):
        # Give each card one sample first. Fill unused GPU slots with subsequent
        # samples from those cards, preserving frame order within each sequence.
        slots = max(len(tasks), size)
        owners, frames = [], []
        for offset in range(slots):
            count = len(frames)
            for task in tasks:
                sample = len(task.rows) + offset
                if task.error or sample * task.repeat >= 30:
                    continue
                try:
                    frames.append(task.read(sample))
                    owners.append(task)
                except Exception as exc:
                    task.error = str(exc) or type(exc).__name__
                if len(frames) == slots:
                    break
            if len(frames) in (count, slots):
                break
        # Capacity may have dropped since the cards were admitted.
        for i in range(0, len(frames), size):
            self.batch(owners[i:i+size], frames[i:i+size])

    def run(self):
        # Check for new arrivals after every inference pass.
        tasks = []
        while True:
            if not tasks:
                request = self.receive(wait=True)
                if request is None:
                    return
                task = Task(self, request)
                if not task.advance():
                    continue
                tasks.append(task)
            while len(tasks) < min(self.limit, capacity()):
                request = self.receive(wait=False)
                if request is None:
                    break
                task = Task(self, request)
                if task.advance():
                    tasks.append(task)
            self.step(tasks, min(self.limit, capacity()))
            for task in tasks[:]:
                if task.error or len(task.rows)*task.repeat == 30:
                    task.advance()
                    tasks.remove(task)
            if not tasks:
                self.current = None
                import torch
                torch.cuda.empty_cache()


def run():
    preload = "--preload" in sys.argv
    api, client = start()
    if preload:
        try:
            warm_up(api)
        except Exception:
            pass
    worker = Worker(api, client)
    worker.install()
    worker.run()


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    run()
