"""Photo sources for the raw storyboard. All Maya/Qt work stays on the UI thread."""
from collections import OrderedDict
import base64
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import tempfile

try:
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
except ImportError:
    from PySide2 import QtCore as C, QtGui as G, QtWidgets as W

from .adv import ApplyError
from .photo_cards import _validate_source

_IDS = itertools.count(1)
_LIMIT = 12 * 1024 * 1024
_VIEW = (1., 0., 0.)


def clipboard_photo(image):
    """Persist a normalized local PNG so ordinary photo drafts can reopen it."""
    if image.isNull() or min(image.width(), image.height()) < 32:
        raise ValueError("截圖太小，請重新擷取單人全身照片。")
    if max(image.width(), image.height()) > 1280:
        image = image.scaled(1280, 1280, C.Qt.KeepAspectRatio, C.Qt.SmoothTransformation)
    if min(image.width(), image.height()) < 32:
        raise ValueError("截圖過窄，請重新擷取。")
    image = image.convertToFormat(G.QImage.Format_RGB888)
    image.setDevicePixelRatio(1.)
    buf = C.QBuffer()
    if not buf.open(C.QIODevice.WriteOnly) or not image.save(buf, "PNG"):
        raise OSError("無法轉換剪貼簿圖片。")
    data = bytes(buf.data())
    digest = hashlib.sha256(data).hexdigest()
    base = os.environ.get("LOCALAPPDATA") or C.QStandardPaths.writableLocation(C.QStandardPaths.GenericDataLocation)
    if not base:
        raise OSError("找不到本機快取資料夾。")
    directory = Path(base) / "FlowHMRBridge" / "Clipboard"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ("截圖_" + digest[:20] + ".png")
    if not path.is_file() or path.stat().st_size != len(data) or path.read_bytes() != data:
        out = C.QSaveFile(str(path))
        if not out.open(C.QIODevice.WriteOnly) or out.write(data) != len(data) or not out.commit():
            raise OSError(out.errorString())
    return Photo(path, G.QPixmap.fromImage(image), digest)


def clipboard_has_image():
    mime = W.QApplication.clipboard().mimeData()
    return bool(mime and mime.hasImage())


def load_image(path):
    if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        raise ValueError("請選擇 PNG、JPG 或 WebP。")
    if path.stat().st_size > _LIMIT:
        raise ValueError("照片超過 12 MB。")
    data = path.read_bytes()
    buf = C.QBuffer()
    buf.setData(data)
    buf.open(C.QIODevice.ReadOnly)
    reader = G.QImageReader(buf)
    reader.setAutoTransform(True)
    size = reader.size()
    if min(size.width(), size.height()) < 32 or size.width()*size.height() > 64000000:
        raise ValueError("圖片尺寸無效或超過 6400 萬像素。")
    if max(size.width(), size.height()) > 1280:
        reader.setScaledSize(size.scaled(1280, 1280, C.Qt.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError("無法解碼圖片，請改用 JPG 或 PNG。")
    return G.QPixmap.fromImage(image), hashlib.sha256(data).hexdigest()


class Photo:
    def __init__(self, path, pixmap, digest):
        self.path, self.image, self.digest = path, pixmap, digest
        self.key = "p" + str(next(_IDS))
        self.status = "等待計算"
        self.detail = ""
        self.source = None
        self.progress = 0
        self.fast = False
        self.force = False

    def finish(self, source):
        _validate_source(source)
        if source["meta"]["frames"] != 30:
            raise ValueError("照片姿勢幀數不符，請重新計算。")
        self.source = source
        self.status = "完成"

    def pack(self):
        return {"meta": self.source["meta"], "data": base64.b64encode(self.source["data"]).decode("ascii")}

    def fault(self, detail):
        self.detail = str(detail)[-800:]
        message = self.detail.lower()
        if "memory" in message or "out of ram" in message:
            self.status = "記憶體不足"
        elif "person" in message or "detect" in message:
            self.status = "未辨識到單人"
        elif "逾時" in message:
            self.status = "計算逾時"
        else:
            self.status = "計算失敗"


def source_key(card):
    return card.photo.key if card.photo else card.source.value()


def check_cards(cards, raw):
    issues = []
    for i, card in enumerate(sorted(cards, key=lambda c: c.destination.value()), 1):
        p = card.photo
        if p and not raw:
            return "圖片卡僅支援原始動作模式，請切回原始動作或還原影片來源。"
        if p and not p.source:
            issues.append(f"{i} 卡 {p.status}")
        if not p and card.source.value() < 0:
            issues.append(f"{i} 卡 未指定來源")
    if cards and all(c.photo for c in cards):
        issues.append("至少需要一張影片卡，請還原影片或新增幀點")
    return " · ".join(issues)


def bake_inputs(cards, raw):
    reason = check_cards(cards, raw)
    if reason:
        raise ApplyError(reason)
    photos, video = {}, []
    for card in cards:
        dest = card.destination.value()
        if card.photo:
            src = card.photo.source
            photos[dest] = (src, src["meta"]["frames"] // 2)
        else:
            video.append((card.source.value(), dest))
    return video, photos


class PhotoController(C.QObject):
    def __init__(self, board):
        super().__init__(board)
        self.board = board
        self.editor = board.editor
        self.queue = []
        self.worker = None
        self.cache = OrderedDict()
        self.idle = C.QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.setInterval(90000)
        self.idle.timeout.connect(self.retire)
        self.running = {}  # unique photo key -> (card/photo pairs, temporary directory)
        self.deadline = C.QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.timeout)
        self.held = None
        W.QApplication.clipboard().dataChanged.connect(self.refresh_hint)

    def refresh_hint(self):
        if self.board.sheet.isVisible():
            for row in self.board.visible_tiles:
                if row.thumb.underMouse():
                    row.thumb.update()

    def hovered_card(self):
        app = W.QApplication
        if (not self.board.key or not self.editor.raw_mode or
                not self.board.sheet.isVisible() or not self.board.sheet.isEnabled() or
                app.activeModalWidget() or app.activePopupWidget()):
            return None
        widget = app.widgetAt(G.QCursor.pos())
        if not widget or not widget.isEnabled():
            return None
        for row in self.board.visible_tiles:
            if (widget is row.thumb or row.thumb.isAncestorOf(widget)) and row.card in self.editor.cards:
                return row.card
        return None

    def eventFilter(self, watched, event):
        # Override the shortcut first, perform the operation on key press only.
        if event.type() == C.QEvent.KeyRelease and not event.isAutoRepeat() and event.key() == self.held:
            self.held = None
        if event.type() not in (C.QEvent.ShortcutOverride, C.QEvent.KeyPress):
            return False
        if event.modifiers() != C.Qt.ControlModifier or event.key() not in (C.Qt.Key_V, C.Qt.Key_Z):
            return False
        # Holding Undo must not reach Maya after the last local undo has been consumed.
        if event.isAutoRepeat() and event.key() == self.held:
            event.accept()
            return True
        card = self.hovered_card()
        if card is None:
            return False
        paste = event.key() == C.Qt.Key_V
        if paste and not clipboard_has_image():
            return False
        if not paste and not getattr(card, "paste_history", None):
            return False
        event.accept()
        if event.type() == C.QEvent.KeyPress and not event.isAutoRepeat():
            self.held = event.key()
            if paste:
                self.paste(card)
            else:
                self.undo_paste(card)
        return True

    def paste(self, card):
        try:
            photo = clipboard_photo(W.QApplication.clipboard().image())
        except (OSError, ValueError) as exc:
            W.QMessageBox.warning(self.board, "無法貼上圖片", str(exc))
            return
        if card not in self.editor.cards:
            return
        if card.photo and card.photo.digest == photo.digest and card.photo.source and card.photo.fast == self.board.fast_photos.isChecked():
            return
        views = (getattr(card, "story_video_view", _VIEW), getattr(card, "story_actor_view", _VIEW))
        history = getattr(card, "paste_history", [])
        card.paste_history = history[-4:] + [(card.photo, views)]
        if not card.photo:
            card.video_views = views
        card.story_video_view = card.story_actor_view = _VIEW
        self.editor.select(card)
        self.submit(card, photo)

    def undo_paste(self, card):
        previous, views = card.paste_history.pop()
        self.editor.select(card)
        card.story_video_view, card.story_actor_view = views
        card.photo = previous
        # An earlier request may already have been discarded after a replacement.
        if previous and previous.status in ("排隊中", "準備中…", "計算中…"):
            if not any(previous is photo for targets, _ in self.running.values() for _, photo in targets):
                self.submit(card, Photo(previous.path, previous.image, previous.digest), fast=previous.fast)
                return
        self.changed()

    def changed(self):
        self.editor.refresh()
        self.board.render(follow_selection=False)

    def menu(self, card, button):
        if card not in self.editor.cards:
            return
        self.editor.select(card)
        p = card.photo
        if not p:
            self.choose(card)
            return
        menu = W.QMenu(self.board)
        menu.addAction(("快速 · " if p.fast else "完整 · ") + p.status + " · " + p.path.name[:36].replace("&", "&&")).setEnabled(False)
        menu.addSeparator()
        change = menu.addAction("重新指定檔案…" if p.image is None else "更換照片…")
        retry = menu.addAction("重新計算" if p.source else "重試")
        retry.setEnabled(p.image is not None and p.status not in ("排隊中", "準備中…", "計算中…"))
        other = menu.addAction("完整重算（30 幀）" if p.fast else "快速重算（5 幀）")
        other.setEnabled(retry.isEnabled())
        back = menu.addAction(f"還原影片來源 · 第 {card.source.value()} 幀") if card.source.value() >= 0 else None
        clear = menu.addAction("移除照片並清空來源")
        info = menu.addAction("檔案與計算資訊")
        result = menu.exec_(button.mapToGlobal(button.rect().bottomLeft()))
        menu.deleteLater()
        if not result or card not in self.editor.cards or card.photo is not p:
            return
        if result == change:
            self.choose(card)
        elif result in (retry, other):
            self.submit(card, Photo(p.path, p.image, p.digest),
                        fast=p.fast if result == retry else not p.fast, force=True)
        elif result == info:
            W.QMessageBox.information(self.board, "照片資訊", f"{p.path}\n{p.status}\n{p.detail}")
        elif result == back or result == clear:
            if result == clear:
                if W.QMessageBox.question(self.board, "移除照片", "清空此卡的來源並保留 Maya 目的幀？") != W.QMessageBox.Yes:
                    return
                with C.QSignalBlocker(card.source):
                    card.source.setValue(-1)
            card.paste_history = []
            card.photo = None
            card.story_video_view, card.story_actor_view = getattr(card, "video_views", (_VIEW, _VIEW))
            self.changed()

    def choose(self, card):
        name, _ = W.QFileDialog.getOpenFileName(self.board, "選擇單人全身照片", "", "圖片 (*.png *.jpg *.jpeg *.webp)")
        if not name or card not in self.editor.cards:
            return
        try:
            path = Path(name)
            image, digest = load_image(path)
        except (ValueError, OSError) as exc:
            W.QMessageBox.warning(self.board, "無法載入照片", str(exc))
            return
        card.paste_history = []
        if not card.photo:
            card.video_views = (getattr(card, "story_video_view", _VIEW), getattr(card, "story_actor_view", _VIEW))
        card.story_video_view = card.story_actor_view = _VIEW
        self.submit(card, Photo(path, image, digest))

    def submit(self, card, photo, *, fast=None, force=False):
        if not self.board.key or not self.editor.raw_mode:
            W.QMessageBox.warning(self.board, "無法計算", "請先選取已完成的本機 FlowHMR 影片任務。")
            return
        photo.fast = self.board.fast_photos.isChecked() if fast is None else fast
        photo.force = force
        card.photo = photo
        photo.status = "排隊中"
        root = Path(self.board.key[0])
        self.queue = [task for task in self.queue if self.current(*task[:2])]
        if self.reuse(card, photo, root):
            self.changed()
            return
        self.queue.append((card, photo, root))
        self.start_next()
        if photo.status == "排隊中":
            self.changed()

    def current(self, card, photo):
        return card in self.editor.cards and card.photo is photo

    def reconnect(self, card):
        """Reconnect a restored card without duplicating an in-flight calculation."""
        photo = card.photo
        if not photo or photo.status not in ("排隊中", "準備中…", "計算中…"):
            return
        for targets, _ in self.running.values():
            for i, (_, pending) in enumerate(targets):
                if pending is photo:
                    targets[i] = (card, photo)
                    return
        for i, (_, pending, root) in enumerate(self.queue):
            if pending is photo:
                self.queue[i] = (card, photo, root)
                return
        self.submit(card, photo, fast=photo.fast, force=photo.force)

    def cached(self, photo, root):
        key = root, photo.digest, photo.fast
        if photo.force or key not in self.cache:
            return False
        self.cache.move_to_end(key)
        photo.finish(self.cache[key])
        photo.detail = "沿用本次工作階段的相同照片結果"
        return True

    def reuse(self, card, photo, root):
        # A duplicate can join a running request even behind a full queue.
        if self.cached(photo, root):
            return True
        if photo.force or not self.running or root != self.worker_root:
            return False
        for targets, _ in self.running.values():
            first = targets[0][1]
            if (first.digest, first.fast) == (photo.digest, photo.fast):
                photo.status, photo.progress = first.status, first.progress
                targets.append((card, photo))
                return True
        return False

    def preload(self):
        if (self.board.key and self.editor.raw_mode and not self.board.sheet.isHidden()
                and not self.worker and not self.running):
            root = Path(self.board.key[0])
            if (root / "runtime/python.exe").is_file() and (root / "tools/web/server.py").is_file():
                self.spawn(root, preload=True)
                self.idle.start()

    def spawn(self, root, preload=False):
        proc = self.worker = C.QProcess(self)
        self.worker_root = root
        self.timed_out = False
        self.detail = ""
        self.buffer = b""
        proc.setWorkingDirectory(str(root))
        proc.setProcessChannelMode(C.QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda: self.progress(proc))
        proc.finished.connect(lambda *_: self.exited(proc))
        proc.errorOccurred.connect(lambda *_: self.exited(proc) if proc.state() == C.QProcess.NotRunning else None)
        args = ["-I", "-B", "-u", str(Path(__file__).with_name("photo_worker.py"))]
        proc.start(str(root / "runtime/python.exe"), args + (["--preload"] if preload else []))

    def retire(self):
        if self.running or not self.worker:
            return
        proc, self.worker = self.worker, None
        self.idle.stop()
        proc.closeWriteChannel()
        C.QTimer.singleShot(5000, lambda: self.board.stop_orphan(proc))

    def start_next(self):
        while self.queue:
            card, photo, root = self.queue[0]
            if self.running and self.worker_root != root:
                break
            self.queue.pop(0)
            if not self.current(card, photo):
                continue
            if self.reuse(card, photo, root):
                self.changed()
                continue
            if len(self.running) >= 4:
                self.queue.insert(0, (card, photo, root))
                break
            try:
                if not (root / "runtime/python.exe").is_file() or not (root / "tools/web/server.py").is_file():
                    raise ValueError("請檢查 FlowHMR 資料夾及執行環境。")
                temp = tempfile.TemporaryDirectory(prefix="flowhmr_card_", ignore_cleanup_errors=True)
                # Qt's highest PNG quality minimizes compression on the Maya UI
                # thread. Only this short-lived worker input uses the larger file.
                if not photo.image.save(str(Path(temp.name) / "input.png"), "PNG", 100):
                    temp.cleanup()
                    raise OSError("無法建立暫存圖片")
            except (OSError, ValueError) as exc:
                photo.fault(exc)
                self.changed()
                continue
            self.idle.stop()
            if self.worker and self.worker_root != root:
                self.retire()
            if not self.worker:
                self.spawn(root)
            proc = self.worker
            if proc is None:
                temp.cleanup()
                photo.fault("無法啟動 FlowHMR，請檢查執行環境。")
                self.changed()
                continue
            self.running[photo.key] = ([(card, photo)], temp)
            photo.status = "準備中…"
            photo.progress = 0
            if not self.deadline.isActive():
                self.deadline.start(780000)
            self.changed()
            if proc.write((json.dumps([photo.key, temp.name, photo.fast])+"\n").encode()) < 0:
                proc.kill()
                return
        if self.worker and not self.running:
            if self.board.sheet.isHidden():
                self.retire()
            else:
                self.idle.start()

    def progress(self, proc):
        if proc is not self.worker:
            return
        self.buffer += bytes(proc.readAllStandardOutput())
        lines = self.buffer.split(b"\n")
        self.buffer = lines.pop()[-4096:]
        refresh = repaint = False
        for line in lines:
            if not line.startswith(b"BRIDGE:"):
                self.detail = (self.detail + line.decode("utf8", "replace") + "\n")[-1400:]
                continue
            try:
                key, state, value = json.loads(line[7:])
                if key not in self.running:
                    continue
                if state == "progress":
                    value = max(0, min(99, int(value)))
            except (TypeError, ValueError, OverflowError):
                continue
            self.deadline.start(780000)
            if state in ("done", "error"):
                error = (str(value) or "照片計算失敗") if state == "error" else ""
                self.finished(key, error)
                continue
            targets, _ = self.running[key]
            for card, photo in targets:
                if state == "running":
                    photo.status = "計算中…"
                elif state == "progress":
                    photo.progress = max(photo.progress, value)
            if any(self.current(*pair) for pair in targets):
                if state == "running":
                    refresh = True
                elif state == "progress":
                    repaint = True
        # A single batch can deliver several samples for multiple cards at once.
        if refresh:
            self.changed()
        elif repaint and self.board.sheet.isVisible():
            self.board.paint_images()

    def timeout(self):
        if self.running and self.worker:
            self.timed_out = True
            self.worker.kill()

    def exited(self, proc):
        if self.worker is proc:
            self.progress(proc)
            self.worker = None
            error = "姿勢計算逾時" if self.timed_out else (self.detail.strip() or proc.errorString())
            for key in list(self.running):
                self.finished(key, error or "FlowHMR 背景程序已結束")
        proc.deleteLater()

    def finished(self, key, error):
        targets, temp = self.running.pop(key)
        if not self.running:
            self.deadline.stop()
        folder = Path(temp.name)
        try:
            if error:
                raise ValueError(error)
            source = {"meta": json.loads((folder / "meta.json").read_text(encoding="utf8")),
                      "data": (folder / "motion.bin").read_bytes()}
            for _, photo in targets:
                photo.finish(source)
            primary = targets[0][1]
            cache_key = self.worker_root, primary.digest, primary.fast
            self.cache[cache_key] = source
            self.cache.move_to_end(cache_key)
            if len(self.cache) > 64:
                self.cache.popitem(last=False)
        except (ValueError, OSError, OverflowError) as exc:
            for _, photo in targets:
                photo.fault(exc)
        finally:
            temp.cleanup()
            if any(self.current(*pair) for pair in targets):
                self.changed()
            C.QTimer.singleShot(0, self.start_next)

    def draft_menu(self, button):
        if not self.board.key:
            return
        menu = W.QMenu(self.board)
        save = menu.addAction("儲存分鏡草稿…")
        load = menu.addAction("讀取分鏡草稿…")
        result = menu.exec_(button.mapToGlobal(button.rect().bottomLeft()))
        menu.deleteLater()
        if not result:
            return
        choose = W.QFileDialog.getSaveFileName if result == save else W.QFileDialog.getOpenFileName
        name, _ = choose(self.board, result.text(), "", "FlowHMR 分鏡草稿 (*.json)")
        if not name:
            return
        try:
            if result == save:
                self.save(Path(name))
            elif result == load:
                if self.editor.cards and W.QMessageBox.question(
                        self.board, "讀取草稿", "以草稿取代目前分鏡？未儲存的幀點會被取代。") != W.QMessageBox.Yes:
                    return
                self.restore(Path(name))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
            W.QMessageBox.warning(self.board, "分鏡草稿", str(exc)[:300] or "無法讀寫草稿。")

    def save(self, path):
        entries = []
        for c in self.editor.cards:
            row = dict(frame=c.source.value(), dest=c.destination.value(),
                       scene=getattr(c, "story_scene", ""),
                       views=[getattr(c, attr, _VIEW) for attr in self.board.image_sliders],
                       video_views=getattr(c, "video_views", (_VIEW, _VIEW)))
            if c.photo:
                p = c.photo
                row["photo"] = dict(path=str(p.path), sha=p.digest, fast=p.fast,
                                    motion=p.pack() if p.source else None)
            entries.append(row)
        document = dict(format="FlowHMR.story.1", job=self.board.key[1], cards=entries,
                        zoom=self.board.zoom.value(), columns=[s.value() for s in self.board.image_sliders.values()])
        data = json.dumps(document, ensure_ascii=False, allow_nan=False).encode("utf8")
        if len(data)>64*1024*1024 or len(entries)>1000:
            raise ValueError("草稿上限為 1000 卡、64 MB。")
        output = C.QSaveFile(str(path))
        if not output.open(C.QIODevice.WriteOnly) or output.write(data) != len(data) or not output.commit():
            raise OSError(output.errorString())
        self.board._set_feedback("草稿已儲存")

    def restore(self, path):
        from .timing import playback_bounds
        if path.stat().st_size>64*1024*1024:
            raise ValueError("草稿檔案過大。")
        doc = json.loads(path.read_text(encoding="utf8"))
        if doc.get("format") != "FlowHMR.story.1" or doc.get("job") != self.board.key[1]:
            raise ValueError("請選擇此影片任務的分鏡草稿。")
        def number(n, lo, hi):
            if type(n) is not int or not lo <= n <= hi:
                raise ValueError("數值超出目前影片、Maya 播放範圍或草稿限制。")
            return n
        def views(data):
            left, right = data
            for zoom, x, y in (left, right):
                if not all(type(n) in (float,int) and math.isfinite(n) and abs(n) < 1000 for n in (zoom,x,y)) or zoom <= 0:
                    raise ValueError("草稿構圖數值無效。")
            return tuple(left), tuple(right)
        cards = doc["cards"]
        if not isinstance(cards, list) or not isinstance(doc.get("columns"), list):
            raise ValueError("分鏡草稿結構無效。")
        number(len(cards), 0, 1000)
        top = number(doc["zoom"], self.board.zoom.minimum(), self.board.zoom.maximum())
        if len(doc["columns"]) != len(self.board.image_sliders):
            raise ValueError("草稿欄位不符。")
        scales = [number(v,s.minimum(),s.maximum()) for v,s in zip(doc["columns"], self.board.image_sliders.values())]
        bounds = playback_bounds()
        rows, loaded = [], {}
        for row in cards:
            frame = number(row["frame"], -1, self.board.key[2]-1)
            dest = number(row["dest"], *bounds)
            photo = None
            if row.get("photo"):
                item = row["photo"]
                filename = Path(item["path"])
                if not isinstance(item["sha"], str) or len(item["sha"]) != 64:
                    raise ValueError("照片識別碼無效。")
                if not filename.is_absolute() or str(filename).startswith(("//", chr(92)*2)):
                    raise ValueError("照片請使用本機絕對路徑。")
                photo = Photo(filename, None, item["sha"])
                photo.fast = item.get("fast") is True
                try:
                    if filename not in loaded:
                        loaded[filename] = load_image(filename)
                    image, digest = loaded[filename]
                    if digest != photo.digest:
                        photo.status = "照片已變更"
                    else:
                        photo.image = image
                        motion = item["motion"]
                        if motion:
                            photo.finish(dict(meta=motion["meta"], data=base64.b64decode(motion["data"], validate=True)))
                        else:
                            photo.status = "請重試"
                except OSError:
                    photo.status = "照片遺失"
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    photo.fault(exc)
            rows.append((frame, dest, str(row["scene"])[:64], views(row["views"]), views(row["video_views"]), photo))
        # No live cards are replaced until the whole file has passed validation.
        self.board.stop_play()
        self.editor.clear_points()
        self.board.zoom.setValue(top)
        for s, value in zip(self.board.image_sliders.values(), scales):
            s.setValue(value)
        for frame, dest, scene, framing, saved, photo in rows:
            c = self.editor.insert_point(frame, dest, refresh=False)
            c.story_scene, c.video_views, c.photo = scene, saved, photo
            c.story_video_view, c.story_actor_view = framing
        self.changed()
        self.board._set_feedback("草稿已讀取")
