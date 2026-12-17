"""Display source samples and scene keys within Maya's fixed playback ruler."""
import math
from typing import NamedTuple

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:
    from PySide2 import QtCore, QtGui, QtWidgets


_RULER_HEIGHT = 21
_RULER_TEXT_HEIGHT = 14
_HANDLE_SIZE = 6
_CONFLICT_INK = "#ff928a"


class _TrackDrag(NamedTuple):
    row: int
    lane: int
    action: str
    press_x: int
    start: int
    end: int
    frames_per_pixel: float


class _DestinationConflict(NamedTuple):
    row: int
    first: float
    last: float


def ticks(low, high, width):
    if high <= low:
        return [low]
    interval = (high - low) / max(1, width // 90)
    unit = 10 ** math.floor(math.log10(interval))
    step = next(n * unit for n in (1, 2, 5, 10) if n * unit >= interval)
    return [i * step for i in range(math.ceil(low / step), math.floor(high / step + 1e-8) + 1)]


class _Ruler(QtWidgets.QWidget):
    """A fixed header sharing the scrollable rows' exact seconds-to-pixel mapping."""
    previewSeek = QtCore.Signal(float)
    preview_frame = None
    _preview_drag = False

    def set_preview(self, frame):
        if frame == self.preview_frame:
            return
        if (frame is None) != (self.preview_frame is None):
            self.setToolTip(self._tip + (" 拖曳紫色播放頭可預覽分鏡，不移動 Maya。" if frame is not None else ""))
        self.preview_frame = frame
        if frame is None:
            self._preview_drag = False
        self.update()
        self.timeline.update()

    def preview_x(self):
        return self.timeline._track_x(self.preview_frame / self.timeline.rates[1])

    def _preview_hit(self, pos):
        return (self.preview_frame is not None and pos.y() < _RULER_TEXT_HEIGHT
                and abs(pos.x() - self.preview_x()) <= 8)

    def __init__(self, timeline):
        super().__init__()
        self.timeline = timeline
        self.setFixedHeight(_RULER_HEIGHT)
        self.setMouseTracking(True)
        self._grab_offset = None
        self.setToolTip("每個刻度依序顯示動捕幀與 Maya 幀。拖曳黃色三角形可移動 Maya 播放頭。")
        self._tip = self.toolTip()

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self._grab_offset = None
            if self._preview_hit(event.pos()):
                self._preview_drag = True
                self._preview_offset = event.pos().x() - self.preview_x()
                self.setCursor(QtCore.Qt.ClosedHandCursor)
                event.accept()
                return
            if self.timeline.playhead_handle().containsPoint(event.pos(), QtCore.Qt.OddEvenFill):
                self._grab_offset = event.pos().x() - self.timeline.playhead_x()
                self.setCursor(QtCore.Qt.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._preview_drag and event.buttons() & QtCore.Qt.LeftButton:
            t = self.timeline
            ratio = (event.pos().x() - self._preview_offset - t.ORIGIN) / max(1, t.track_width)
            self.previewSeek.emit(round((t.low + min(1, max(0, ratio)) * (t.high - t.low)) * t.rates[1]))
            event.accept()
            return
        if self._grab_offset is not None and event.buttons() & QtCore.Qt.LeftButton:
            self.timeline.seek(event.pos().x() - self._grab_offset)
            event.accept()
            return
        if self._preview_hit(event.pos()) or self.timeline.playhead_handle().containsPoint(event.pos(), QtCore.Qt.OddEvenFill):
            self.setCursor(QtCore.Qt.OpenHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton and (self._preview_drag or self._grab_offset is not None):
            self._preview_drag = False
            self._grab_offset = None
            self.unsetCursor()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def hideEvent(self, event):
        self._preview_drag = False
        self._grab_offset = None
        self.unsetCursor()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        try:
            self.timeline.draw_ruler(painter, self.rect())
            if self.preview_frame is not None:
                x = self.preview_x()
                painter.setPen(QtCore.Qt.NoPen)
                painter.setBrush(QtGui.QColor("#c08aff"))
                painter.translate(x, _RULER_TEXT_HEIGHT)
                painter.scale(1, -1)
                painter.translate(-self.timeline.playhead_x(), -_RULER_TEXT_HEIGHT)
                painter.drawPolygon(self.timeline.playhead_handle())
        finally:
            painter.end()


class RangeTimeline(QtWidgets.QWidget):
    selected = QtCore.Signal(int)
    trackEdited = QtCore.Signal(int, int, str, int, int, int)
    seekRequested = QtCore.Signal(float)
    ROW, EDITOR, ORIGIN = 108, 278, 158
    LANE_TOP, LANE_STEP = 29, 28
    BAR_HEIGHT = 19
    METHOD_DIVIDER = 52
    CONFLICT_WORD = "重疊"
    SHOW_CONFLICT_BANDS = True

    def __init__(self):
        super().__init__()
        self.ruler = _Ruler(self)
        self.row_count = 0
        self.active = -1
        self.frame = 0
        self.automatic = False
        self.bounds = (0, 1)
        self.source_count = None
        self.source_span = (0, 1)
        self._drag = None
        self._last_delta = 0
        self._bands = []
        self._badges = []
        self._pulse_clock = QtCore.QElapsedTimer()
        self._pulse = QtCore.QTimer(self)
        self._pulse.setInterval(50)
        self._pulse.timeout.connect(self._pulse_update)
        self.setMouseTracking(True)
        self.setMinimumWidth(self.ORIGIN + self.EDITOR + 220)
        self.set_plan([], 30, 30)
        self.setToolTip("拖曳區段中央可平移，拖曳動捕區段的兩端可調整起訖幀。"
                        "自動連續排列時只能拖曳第一段 Maya 目的區段。")

    def set_plan(self, plan, source, scene):
        self.plan = plan
        tracks = [((s.start, s.end), (s.first, s.last)) for s in plan]
        self._set_tracks(tracks, source, scene)

    def set_limits(self, bounds, source_count):
        if bounds != self.bounds or source_count != self.source_count:
            self._finish_drag()
            self.bounds, self.source_count = bounds, source_count

    def source_window(self, source, scene):
        # Source sample zero aligns with the start of Maya playback, even at 1001.
        low, high = self.bounds
        return 0, (high - low) * source / scene

    def _set_tracks(self, tracks, source, scene):
        if self._drag and self.rates != (source, scene):
            self._drag = None
        self.tracks, self.rates = tracks, (source, scene)
        self.destination_conflicts = [[] for _ in tracks]
        for row, (_, (start, end)) in enumerate(tracks):
            for other, (_, (previous_start, previous_end)) in enumerate(tracks[:row]):
                first, last = max(start, previous_start), min(end, previous_end)
                # Match the tolerance used when validating Maya destination keys.
                if first <= last + 1e-7:
                    last = max(first, last)
                    self.destination_conflicts[row].append(_DestinationConflict(other, first, last))
                    self.destination_conflicts[other].append(_DestinationConflict(row, first, last))
        self.low, self.high = (frame / scene for frame in self.bounds)
        if self.SHOW_CONFLICT_BANDS:
            self._bands = []
            for first, last in sorted({(hit.first, hit.last) for hits in self.destination_conflicts for hit in hits}):
                first, last = max(first, self.bounds[0]), min(last, self.bounds[1])
                if first > last:
                    continue
                if self._bands and first <= self._bands[-1][1]:
                    self._bands[-1] = self._bands[-1][0], max(last, self._bands[-1][1])
                else:
                    self._bands.append((first, last))
            self._layout_conflict_badges()
            self._sync_pulse()
        if self._drag is None:
            start, end = self.source_window(source, scene)
            self.source_span = start, end
            self.ruler.setToolTip(f"動捕 {start:g}–{end:g} 幀 / Maya {self.bounds[0]:g}–{self.bounds[1]:g} 幀。"
                                  "拖曳黃色三角形可移動 Maya 播放頭。")
        self.ruler.update()
        self.update()

    def set_row_count(self, count):
        # Keep the editors accessible even while an invalid input prevents a plan.
        self.row_count = count
        self.setFixedHeight(max(1, count) * self.ROW)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_conflict_badges()
        self.ruler.update()

    def _layout_conflict_badges(self):
        self._badges = []
        font = self.font()
        font.setPixelSize(11)
        font.setBold(True)
        metrics = QtGui.QFontMetrics(font)
        rows = {}
        for first, last in self._bands:
            frames = f"{first:.10g}" if first == last else f"{first:.10g}–{last:.10g}"
            center = (self._lane_x(1, first) + self._lane_x(1, last)) // 2
            row = next(i for i, hits in enumerate(self.destination_conflicts)
                       if any(hit.first <= last and hit.last >= first for hit in hits))
            groups = rows.setdefault(row, [])
            anchors = [center]
            # A wider merged label can reach a previously separate label on its left.
            while True:
                caption = f"Maya 目的幀重疊  {frames}"
                width = min(self.track_width, metrics.horizontalAdvance(caption) + 12)
                middle = (anchors[0] + anchors[-1]) // 2
                left = max(self.ORIGIN, min(middle - width // 2, self.ORIGIN + self.track_width - width))
                box = QtCore.QRect(left, row * self.ROW + 1, width, 16)
                if not groups or groups[-1][0].right() + 5 < left:
                    groups.append((box, frames, anchors))
                    break
                _, previous_frames, previous_anchors = groups.pop()
                frames = previous_frames + "、" + frames
                anchors = previous_anchors + anchors
        self._badges = [(box, f"Maya 目的幀重疊  {frames}", anchors)
                        for groups in rows.values() for box, frames, anchors in groups]

    def _pulse_update(self):
        if self._bands:
            self.update()
        elif self.active >= 0:
            self.update(0, self.active * self.ROW, 115, self.ROW)

    def _sync_pulse(self):
        if self.isVisible() and (self._bands or 0 <= self.active < self.row_count):
            if not self._pulse.isActive():
                self._pulse_clock.start()
                self._pulse.start()
        else:
            self._pulse.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_pulse()

    def mousePressEvent(self, event):
        index = event.pos().y() // self.ROW
        if event.button() == QtCore.Qt.LeftButton and 0 <= index < self.row_count:
            self._drag = self._hit_track(event.pos())
            self._last_delta = 0
            self.selected.emit(index)
            if self._drag:
                self.setCursor(QtCore.Qt.ClosedHandCursor if self._drag.action == "move"
                               else QtCore.Qt.SizeHorCursor)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag and event.buttons() & QtCore.Qt.LeftButton:
            drag = self._drag
            delta = round((event.pos().x() - drag.press_x) * drag.frames_per_pixel)
            if delta != self._last_delta:
                self._last_delta = delta
                self.trackEdited.emit(drag.row, drag.lane, drag.action, drag.start, drag.end, delta)
            event.accept()
            return
        hit = self._hit_track(event.pos())
        if hit:
            self.setCursor(QtCore.Qt.OpenHandCursor if hit.action == "move" else QtCore.Qt.SizeHorCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton and self._drag:
            self._finish_drag()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def hideEvent(self, event):
        self._pulse.stop()
        self._finish_drag()
        super().hideEvent(event)

    def _finish_drag(self):
        if self._drag:
            self._drag = None
            self._set_tracks(self.tracks, *self.rates)
        self.unsetCursor()

    def _hit_track(self, point):
        row, y = divmod(point.y(), self.ROW)
        if not 0 <= row < len(self.tracks) or point.x() >= self.width() - self.EDITOR:
            return None
        for lane, (start, end) in enumerate(self.tracks[row]):
            if lane and (start < self.bounds[0] or round(end, 8) > self.bounds[1]):
                continue
            top = self.LANE_TOP + lane * self.LANE_STEP
            first, last = self._lane_x(lane, start), self._lane_x(lane, end)
            x = point.x()
            if not (top <= y < top + self.BAR_HEIGHT and first - _HANDLE_SIZE <= x <= last + _HANDLE_SIZE):
                continue
            if lane == 1 and self.automatic and row != 0:
                return None
            action = "move"
            if lane == 0:
                # A single frame has a center grip and two handles just outside it.
                if last - first <= 2 * _HANDLE_SIZE:
                    if x < first - 2:
                        action = "start"
                    elif x > last + 2:
                        action = "end"
                elif x <= first + _HANDLE_SIZE:
                    action = "start"
                elif x >= last - _HANDLE_SIZE:
                    action = "end"
            return self._track_drag(row, lane, action, x, start, end)
        return None

    def _track_drag(self, row, lane, action, x, start, end):
        low, high = self.bounds if lane else self.source_span
        return _TrackDrag(row, lane, action, x, round(start), round(end),
                          (high - low) / self.track_width)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        try:
            self._draw(painter, event.rect())
        finally:
            painter.end()

    @property
    def track_width(self):
        return self.width() - self.EDITOR - self.ORIGIN - 16

    def _x(self, seconds):
        if self.high == self.low:
            return self.ORIGIN
        return self.ORIGIN + round((seconds - self.low) * self.track_width / (self.high - self.low))

    def _lane_x(self, lane, frame):
        if lane:
            return self._track_x(frame / self.rates[1])
        low, high = self.source_span
        fraction = (frame - low) / (high - low) if high > low else 0
        return self.ORIGIN + round(min(1, max(0, fraction)) * self.track_width)

    def _track_x(self, seconds):
        # During a drag the scale stays fixed, even if a frame moves offscreen.
        return self._x(min(self.high, max(self.low, seconds)))

    def playhead_x(self):
        return self._track_x(self.frame / self.rates[1])

    def playhead_handle(self):
        x = self.playhead_x()
        return QtGui.QPolygon([QtCore.QPoint(x - 5, _RULER_TEXT_HEIGHT),
                               QtCore.QPoint(x + 5, _RULER_TEXT_HEIGHT),
                               QtCore.QPoint(x, _RULER_HEIGHT - 1)])

    def set_frame(self, frame):
        if frame != self.frame:
            self.frame = frame
            self.ruler.update()
            self.update()

    def seek(self, x):
        if x == self.playhead_x():
            return
        fraction = min(1.0, max(0.0, (x - self.ORIGIN) / self.track_width))
        low, high = self.bounds
        frame = min(high, max(low, round(low + fraction * (high - low))))
        if frame != self.frame:
            self.seekRequested.emit(frame)

    @staticmethod
    def _font(p, size):
        font = p.font()
        font.setPixelSize(size)
        font.setBold(True)
        p.setFont(font)
        p.setRenderHint(QtGui.QPainter.Antialiasing)

    def draw_ruler(self, p, bounds):
        self._font(p, 10)
        p.fillRect(bounds, QtGui.QColor("#171717"))
        source_fps, maya_fps = self.rates
        playhead = self.playhead_x()
        # Always label the playback endpoints, even for nonzero scene starts.
        padding = (self.high - self.low) * 88 / self.track_width
        marks = [self.low] + [t for t in ticks(self.low, self.high, self.track_width)
                              if self.low + padding < t < self.high - padding]
        if self.high > self.low:
            marks.append(self.high)
        text_height = _RULER_TEXT_HEIGHT
        p.setPen(QtGui.QColor("#f0f0f0"))
        if self.ORIGIN > 66:
            p.drawText(QtCore.QRect(3, 0, self.ORIGIN - 28, text_height), QtCore.Qt.AlignVCenter,
                       f"動捕 {source_fps:g} / Maya {maya_fps:g} fps")
        p.fillRect(36, text_height, bounds.width() - 78, 1, QtGui.QColor("#515151"))
        metrics = p.fontMetrics()
        for sec in marks:
            x = self._x(sec)
            p.setPen(QtGui.QColor("#ffec00" if x == playhead else "#ffffff"))
            a, b = self.source_span
            fraction = (sec - self.low) / (self.high - self.low) if self.high > self.low else 0
            label = f"{a + fraction * (b - a):.6g} / {sec * maya_fps:.7g}"
            width = metrics.horizontalAdvance(label) + 4
            left = min(x - width // 2, bounds.right() - width - 2)
            p.drawText(QtCore.QRect(left, 0, width, text_height), QtCore.Qt.AlignCenter, label)
        for a, b in zip(marks, marks[1:]):
            for i in range(10):
                height = 4 if i == 0 else 2
                p.fillRect(self._x(a + (b - a) * i / 10), text_height, 1, height, QtGui.QColor("#909090"))
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor("#ffeb00"))
        p.drawPolygon(self.playhead_handle())
        p.setPen(QtGui.QColor("#808080"))
        if self.EDITOR:
            for x in range(bounds.width()-33, bounds.width()-4, 7):
                for y in (6, 13):
                    p.drawPoint(x,y)

    def _curve_overlay(self):
        # Cache the Lime-Wide fade separately from the moving glint.
        if not hasattr(self, "_glint_curve"):
            image = QtGui.QImage(125, self.ROW, QtGui.QImage.Format_ARGB32_Premultiplied)
            image.fill(0)
            painter = QtGui.QPainter(image)
            glow = QtGui.QLinearGradient(6, 0, 123, 0)
            for stop, alpha in ((0, 255), (.22, 245), (.5, 199), (.7, 151), (.93, 23), (1, 0)):
                glow.setColorAt(stop, QtGui.QColor(205, 233, 2, alpha))
            painter.fillRect(image.rect(), glow)
            painter.end()
            self._glint_curve = image
        return self._glint_curve

    def _paint_glint(self, p, y):
        p.save()
        p.translate(0, y)
        p.drawImage(0, 0, self._curve_overlay())
        p.fillRect(100, 15, 1, self.ROW - 30, QtGui.QColor(255, 255, 255, 77))
        p.setClipRect(6, 0, 108, self.ROW, QtCore.Qt.IntersectClip)
        elapsed = self._pulse_clock.elapsed() if self._pulse_clock.isValid() else 0
        sweep = (elapsed % 5000) * .062 - 50
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        for x in range(8, 184, 4):
            strength = math.exp(-((x - sweep) / 19) ** 2)
            for shift, ink, opacity in ((0, "#fdffb4", 13 + 74 * strength),
                                        (2, "#272010", 12 + 39 * strength)):
                fade = QtGui.QLinearGradient(76, 0, 114, 0)
                tint = QtGui.QColor(ink)
                tint.setAlpha(round(opacity))
                fade.setColorAt(0, tint)
                tint.setAlpha(0)
                fade.setColorAt(1, tint)
                p.setPen(QtGui.QPen(QtGui.QBrush(fade), 1.4))
                p.drawLine(x + shift, 0, x + shift - 68, self.ROW)
        p.restore()

    def _paint_surface(self, p, area, edge, i, y, active):
        color = QtGui.QColor
        bottom = y + self.ROW
        fill = QtGui.QLinearGradient(0, y, edge, bottom)
        for stop, ink in ((0, "#171717"), (.29, "#343434"), (.59, "#575757"),
                          (.83, "#939393"), (1, "#dedede")):
            fill.setColorAt(stop, color(ink))
        p.fillRect(area, fill)
        # Broad diagonal reflections with a different phase on successive rows.
        p.setPen(QtCore.Qt.NoPen)
        for x in range(95 + (i % 3) * 47, edge + self.ROW, 158):
            p.setBrush(color(255, 255, 255, 19))
            p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(x, y), QtCore.QPoint(x + 59, y),
                                          QtCore.QPoint(x + 59 - self.ROW, bottom),
                                          QtCore.QPoint(x - self.ROW, bottom)]))
        if active:
            self._paint_glint(p, y)

        p.setPen(color(0, 0, 0, 74) if active else color(255, 255, 255, 37))
        hatch = min(18, self.ROW // 5 + 2)
        for x in range(35, 95, 5):
            p.drawLine(x, y, x - hatch, y + hatch)
            p.drawLine(x + 24 + hatch, bottom - hatch + 1, x + 25, bottom)
        p.setPen(color(0, 0, 0, 145) if active else color(255, 255, 255, 110))
        p.setBrush(QtCore.Qt.NoBrush)
        for cy in (y + 13, bottom - 13):
            p.drawEllipse(QtCore.QPoint(13, cy), 3, 3)
            p.drawLine(6, cy, 20, cy)
            p.drawLine(13, cy - 7, 13, cy + 7)

        panel = QtGui.QLinearGradient(edge, y, edge + self.EDITOR, bottom)
        for stop, ink in ((0, "#d0d0d0"), (.21, "#eeeeee"), (.77, "#dfdfdf"), (1, "#f4f4f4")):
            panel.setColorAt(stop, color(ink))
        p.fillRect(edge, y, self.EDITOR, self.ROW, panel)
        p.fillRect(edge, y + 5, 1, self.ROW - 10, color("#797979"))
        if self.METHOD_DIVIDER is not None:
            p.fillRect(edge + 8, y + self.METHOD_DIVIDER, self.EDITOR - 41, 1, color(0, 0, 0, 55))
        if active:
            x = self.width() - 30
            p.fillRect(x, y, 30, self.ROW, color("#1a1a1c"))
            p.save()
            p.setClipRect(x, y, 30, self.ROW, QtCore.Qt.IntersectClip)
            p.setPen(color(255, 255, 255, 12))
            for dx in range(0, 30 + self.ROW, 4):
                p.drawLine(x + dx, y, x + dx - self.ROW, y + self.ROW)
            p.restore()
            for spread in (9, 6, 3):
                p.fillRect(x-spread, y, 2*spread, self.ROW, color(197,255,0,18))
            p.fillRect(x-1, y, 2, self.ROW, color("#d5ff00"))
        else:
            accent = "#cefb60" if i % 3 == 0 else "#aedfff"
            p.fillRect(self.width() - 30, y, 30, self.ROW, color(accent))
            p.setPen(color(0, 0, 0, 100))
            for dx in (6, 12, 18, 24):
                for dy in range(11, min(30, self.ROW // 2 - 6), 6):
                    p.drawPoint(self.width() - dx, y + dy)
        p.setPen(color(20, 20, 20, 65))
        dots_x = self.ORIGIN + int(self.track_width * (.57 if i % 2 == 0 else .12))
        for dx in range(0, 39, 6):
            for dy in (0, 6, 12):
                p.drawPoint(dots_x + dx, bottom - 22 + dy)

    def _row_background(self, p, i, y):
        active = i == self.active
        edge = self.width() - self.EDITOR
        area = QtCore.QRectF(1, y+2, self.width()-2, self.ROW-5)
        p.save()
        path = QtGui.QPainterPath()
        path.addRoundedRect(area, 6, 6)
        if active:
            path = path.united(self._left_cap(area))
        p.setClipPath(path)
        self._paint_surface(p, area, edge, i, y, active)
        ink = QtGui.QColor("#101010" if active else "#ffffff")
        p.setPen(ink)
        p.setBrush(ink)
        middle = y + self.ROW // 2
        for dx in ((0,8) if active else (3,)):
            p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(12 + dx, middle - 6),
                                          QtCore.QPoint(20 + dx, middle),
                                          QtCore.QPoint(12 + dx, middle + 6)]))
        font = p.font()
        font.setItalic(True)
        font.setPixelSize(min(46, self.ROW - 18) if i < 99 else 30)
        font.setWeight(QtGui.QFont.Black)
        p.setFont(font)
        p.drawText(QtCore.QRect(27,y,75,self.ROW),QtCore.Qt.AlignCenter,f"{i+1:02d}")
        p.restore()
        p.setBrush(QtCore.Qt.NoBrush)
        if active:
            p.fillRect(1, y+2, 6, self.ROW-5, QtGui.QColor("white"))
            p.setPen(QtGui.QPen(QtGui.QColor("white"), 1.2))
        else:
            p.setPen(QtGui.QColor("#686868"))
        p.drawPath(path)

    @staticmethod
    def _left_cap(area):
        cap = QtGui.QPainterPath()
        cap.addRect(QtCore.QRectF(area.left(), area.top(), 12, area.height()))
        return cap

    def _paint_bar(self, p, bar, tint, lane):
        color = QtGui.QColor
        p.save()
        p.setPen(QtCore.Qt.NoPen)
        for spread, alpha in ((3, 17), (2, 28), (1, 54)):
            p.setBrush(color(0, 0, 0, alpha))
            p.drawRoundedRect(bar.adjusted(-spread, 2 - spread, spread, 2 + spread), 4, 4)
        fill = QtGui.QLinearGradient(0, bar.top(), 0, bar.bottom())
        base = color(tint if lane else "#27292b")
        fill.setColorAt(0, base.lighter(108 if lane else 140))
        fill.setColorAt(1, base)
        shape = QtGui.QPainterPath()
        shape.addRoundedRect(QtCore.QRectF(bar), 3, 3)
        p.fillPath(shape, fill)
        p.restore()
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(color("#595959" if lane else tint), 1 if lane else 1.6))
        p.drawPath(shape)

    def _paint_short_label(self, p, marker, text, length, top, tint, lane):
        color = QtGui.QColor
        anchor = marker.center().x()
        left = max(self.ORIGIN, min(anchor - length // 2,
                                    self.ORIGIN + self.track_width - length))
        tag = QtCore.QRect(left, top, length, 18)
        stem_x = max(tag.left() + 3, min(anchor, tag.right() - 3))
        p.setPen(color(tint))
        p.drawLine(stem_x, tag.bottom(), anchor, marker.top())
        p.setBrush(color(tint if lane else "#27292b"))
        p.setPen(color("#595959" if lane else tint))
        p.drawRoundedRect(tag, 3, 3)
        p.setPen(color("#101518" if lane else "#ffffff"))
        p.drawText(tag, QtCore.Qt.AlignCenter, text)
        p.setBrush(QtCore.Qt.NoBrush)

    def _conflict_text(self, hits):
        spans = sorted({(hit.first, hit.last) for hit in hits})
        frames = "、".join(f"{a:g}" if a == b else f"{a:.10g}–{b:.10g}" for a, b in spans)
        return f"{frames}｜與其他 Maya 目的幀{self.CONFLICT_WORD}"

    def event(self, event):
        if event.type() == QtCore.QEvent.ToolTip and self.ORIGIN <= event.pos().x() <= self.ORIGIN + self.track_width:
            for box, caption, _ in self._badges:
                if box.contains(event.pos()):
                    QtWidgets.QToolTip.showText(event.globalPos(), caption, self)
                    return True
            row = event.pos().y() // self.ROW
            if 0 <= row < len(self.destination_conflicts) and self.destination_conflicts[row]:
                QtWidgets.QToolTip.showText(event.globalPos(), self._conflict_text(self.destination_conflicts[row]), self)
                return True
        return super().event(event)

    def _paint_conflict_label(self, p, hits, marker, below=None):
        left, right = self.ORIGIN + 2, self.ORIGIN + self.track_width - 2
        gap, padding, height = 8, 10, 17
        text = self._conflict_text(hits)
        metrics = p.fontMetrics()
        width = metrics.horizontalAdvance(text) + padding
        left_space = marker.left() - left - gap
        right_space = right - marker.right() - gap
        if below is not None and (marker.height() < self.BAR_HEIGHT or max(left_space, right_space) < width):
            width = min(width, right - left)
            anchor = self._lane_x(1, hits[0].first)
            x = max(left, min(anchor - width // 2, right - width))
            box = QtCore.QRect(x, below, width, height)
            start = QtCore.QPoint(anchor, marker.bottom() + 1)
            end = QtCore.QPoint(max(box.left() + 3, min(anchor, box.right() - 3)), box.top())
        else:
            on_left = left_space >= width or (right_space < width and left_space >= right_space)
            available = left_space if on_left else right_space
            if width > available:
                text = text.split("｜", 1)[0]
                width = min(metrics.horizontalAdvance(text) + padding, available)
            if width <= padding:
                return
            x = marker.left() - gap - width if on_left else marker.right() + gap
            box = QtCore.QRect(x, marker.center().y() - height // 2, width, height)
            start = QtCore.QPoint(marker.left() if on_left else marker.right(), box.center().y())
            end = QtCore.QPoint(box.right() if on_left else box.left(), box.center().y())
        ink = QtGui.QColor(_CONFLICT_INK)
        p.setPen(ink)
        p.drawLine(start, end)
        p.setBrush(QtGui.QColor("#362326"))
        p.drawRoundedRect(box, 3, 3)
        p.drawText(box, QtCore.Qt.AlignCenter, metrics.elidedText(text, QtCore.Qt.ElideRight, width - padding))
        p.setBrush(QtCore.Qt.NoBrush)

    def _draw(self, p, clip):
        color, rect = QtGui.QColor, QtCore.QRect
        p.fillRect(self.rect(), color("#171717"))
        self._font(p, 13)
        x = self._x

        def label(box, text, ink="#ededed"):
            p.setPen(color(ink))
            p.drawText(box, QtCore.Qt.AlignCenter, text)

        if not self.row_count:
            label(self.rect(), "請新增範圍", "#b6bcc0")
            return
        marks = ticks(self.low, self.high, self.track_width)
        short_labels = []
        for i in range(self.row_count):
            y = i * self.ROW
            if y + self.ROW < clip.top() or y > clip.bottom():
                continue
            self._row_background(p, i, y)
            if i >= len(self.tracks):
                label(rect(self.ORIGIN, y, self.track_width, self.ROW), "請檢查來源起迄幀")
                continue
            for sec in marks:
                p.fillRect(x(sec), y+3, 1, self.ROW-7, color(20,20,20,54))
            tint = "#60f5bc" if i == self.active else ("#cecece" if i == 0 else "#acdefa")
            for k, (a, b) in enumerate(self.tracks[i]):
                top = y + self.LANE_TOP + k * self.LANE_STEP
                p.save()
                self._font(p, 9)
                title, frames = (("動補", "來源幀"), ("Maya", "目的幀"))[k]
                label(rect(102, top - 4, self.ORIGIN - 108, 14), title)
                label(rect(102, top + 9, self.ORIGIN - 108, 14), frames)
                p.restore()
                if k and (a < self.bounds[0] or round(b, 8) > self.bounds[1]):
                    label(rect(self.ORIGIN, top, self.track_width, 22), "超出 Maya 播放範圍", "#ffdb42")
                    continue
                pos = self._lane_x(k, a)
                bar = rect(pos, top, max(3, self._lane_x(k, b) - pos), self.BAR_HEIGHT)
                label_first, label_last = self.plan[i].guarded_span(self.bounds) if k else (a, b)
                text = f"{label_first} – {label_last:.10g}"
                length = p.fontMetrics().horizontalAdvance(text) + 10
                short = bar.width() < length
                if short:
                    # Keep the marker inside the original drag area. The tag sits
                    # above it, with space for both labels within one row.
                    bar.setTop(top + self.BAR_HEIGHT - 8)
                    tag_top = y + (37 if k else 3)
                    short_labels.append((bar, text, length, tag_top, tint, k))
                self._paint_bar(p, bar, tint, k)
                if not short:
                    label(bar, text, "#101518" if k else "#ffffff")
                if k == 0 and i == self.active:
                    end = self._lane_x(k, b)
                    handles = (pos - 4, end + 4) if end - pos <= 2 * _HANDLE_SIZE else (pos, end)
                    for handle in handles:
                        inset = 2 if short else 4
                        p.fillRect(handle, bar.top() + inset, 2, bar.height() - 2 * inset, color(tint))
        if self._bands:
            elapsed = self._pulse_clock.elapsed() if self._pulse_clock.isValid() else 0
            alpha = round(255 * (0.55 + 0.15 * math.cos(math.tau * elapsed / 2000)))
            for first, last in self._bands:
                left, right = self._lane_x(1, first), self._lane_x(1, last)
                p.fillRect(left, clip.top(), max(2, right - left), clip.height(), color(245, 67, 62, alpha))
        self._draw_playhead(p)
        for params in short_labels:
            self._paint_short_label(p, *params)
        self._font(p, 11)
        for box, caption, anchors in self._badges:
            if box.adjusted(0, 0, 0, 3).intersects(clip):
                p.setBrush(QtGui.QColor("#802b2b"))
                p.setPen(QtGui.QColor("#efa39e"))
                p.drawRoundedRect(box, 4, 4)
                for anchor in anchors:
                    p.drawLine(anchor, box.bottom(), anchor, box.bottom() + 3)
                p.setPen(QtGui.QColor("#ffffff"))
                p.save()
                width = max(box.width() - 8, p.fontMetrics().horizontalAdvance(caption) + 2)
                p.translate(box.left() + 4, box.top())
                p.scale((box.width() - 8) / width, 1)
                p.drawText(QtCore.QRect(0, 0, width, box.height()),
                           QtCore.Qt.AlignCenter | QtCore.Qt.TextSingleLine, caption)
                p.restore()

    def _draw_playhead(self, p):
        current = self.frame / self.rates[1]
        if self.tracks and self.low <= current <= self.high:
            p.fillRect(self._x(current), 0, 2, self.height(), QtGui.QColor("#fff000"))


class _PoseMenu(QtWidgets.QMenu):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowFlag(QtCore.Qt.FramelessWindowHint, True)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground)
        self.setStyleSheet("QMenu { background: #22282c; border: 1px solid #819398;"
                           " border-radius: 7px; padding: 4px; }"
                           "QMenu::item { padding: 4px 18px; }")

    def paintEvent(self, event):
        # Keep Qt's menu scrolling, navigation and hit targets.
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        font = p.font()
        font.setBold(True)
        font.setPixelSize(12)
        p.setFont(font)
        for action in self.actions():
            row = self.actionGeometry(action)
            if not row.intersects(event.rect()):
                continue
            p.fillRect(row, QtGui.QColor("#374a50" if action == self.activeAction() else "#22282c"))
            source, destination = action.text().split("  →  ")
            half = (row.width() - 24) // 2
            for text, left, ink in ((source, row.left()+3, "#96e5bd"),
                                    (destination, row.right()-half-2, action.property("destinationInk"))):
                badge = QtCore.QRect(left, row.top()+3, half, row.height()-6)
                p.setPen(QtCore.Qt.NoPen)
                p.setBrush(QtGui.QColor(ink))
                p.drawRoundedRect(badge, 3, 3)
                p.setPen(QtGui.QColor("#102026"))
                p.drawText(badge, QtCore.Qt.AlignCenter, text)
            p.setPen(QtGui.QColor("#ecf3f3"))
            p.drawText(row, QtCore.Qt.AlignCenter, "→")
        p.end()


class BlockingTimeline(RangeTimeline):
    """Show each source and destination frame as a point on the shared ruler."""

    dashAdvanced = QtCore.Signal()
    ROW = 56
    SHOW_CONFLICT_BANDS = False
    LANE_CENTER, LANE_STEP = 16, 22
    METHOD_DIVIDER = None
    CONFLICT_WORD = "重複"

    def source_window(self, source, scene):
        # Individual poses can still be picked from the entire clip.
        frames = [v for i,(span, _) in enumerate(self.tracks)
                  if not self.photos[i] for v in span if v >= 0]
        start, end = self.low * source, self.high * source
        if self.source_count:
            frames = [0, self.source_count - 1]
        if frames and (min(frames) < start or max(frames) > end or start == end):
            duration = end - start
            start, end = min(0, min(frames)), max(1, max(frames))
            if not self.source_count:
                end = max(end, start + duration)
        return start, end

    ORIGIN, EDITOR = 66, 0

    def __init__(self):
        super().__init__()
        self._pose_badges = []
        self.photos = []
        self.show_photos = False
        self.card_numbers = {}
        self._pulse.timeout.connect(self.dashAdvanced.emit)
        self.setMinimumHeight(108)
        self.setToolTip("菱形調整影片來源。紫色圖片與下方圓點同步調整 Maya 目的幀。")

    def _pulse_update(self):
        self.update()

    def _sync_pulse(self):
        if self.isVisible() and self.tracks and self.active >= 0:
            if not self._pulse.isActive():
                self._pulse_clock.start()
                self._pulse.start()
        else:
            self._pulse.stop()

    def dash_offset(self):
        return -self._pulse_clock.elapsed() / 90 if self._pulse_clock.isValid() else 0

    def _point(self, index, lane):
        if not lane and self.photos[index]:
            return QtCore.QPoint(self._lane_x(1,self.tracks[index][1][0]), self.height()//2)
        frame = self.tracks[index][lane][0]
        y = self.height() - 27 if lane else 27
        return QtCore.QPoint(self._lane_x(lane, frame), y)

    def event(self, event):
        if event.type() == QtCore.QEvent.ToolTip:
            hit = self._hit_track(event.pos())
            if hit:
                source, destination = self.tracks[hit.row]
                photo = self.photos[hit.row]
                label = f"{photo.path.name} · {photo.status}" if photo else (
                    f"動捕 {source[0]}" if source[0]>=0 else "尚未指定來源")
                message = f"{self.card_numbers[hit.row]} 卡 · {label} → Maya {destination[0]}"
                if self.destination_conflicts[hit.row]:
                    message += "（Maya 目的幀重複）"
                QtWidgets.QToolTip.showText(event.globalPos(), message, self)
                return True
            return QtWidgets.QWidget.event(self, event)
        return super().event(event)

    def _hit_track(self, point):
        indices = sorted(range(len(self.tracks)), key=lambda i: i != self.active)
        for index in indices:
            for lane in (0, 1):
                if not lane and not self.photos[index] and self.tracks[index][0][0] < 0:
                    continue
                if (point - self._point(index, lane)).manhattanLength() <= 9:
                    if self.photos[index]:
                        lane = 1
                    frame = self.tracks[index][lane][0]
                    return self._track_drag(index, lane, "move", point.x(), frame, frame)
        return None

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            for box, indices, primary in self._pose_badges:
                if not box.contains(event.pos()):
                    continue
                if len(indices) == 1:
                    self.selected.emit(primary)
                else:
                    menu = _PoseMenu(self)
                    for index in indices:
                        if index != primary:
                            source, dest = self.tracks[index]
                            label = "照片" if self.photos[index] else source[0] if source[0]>=0 else "空白"
                            action = menu.addAction(f"{label}  →  {dest[0]}")
                            action.setProperty("destinationInk", _CONFLICT_INK
                                               if self.destination_conflicts[index] else "#96e5bd")
                            action.setData(index)
                    menu.setMinimumWidth(max(
                        2 * menu.fontMetrics().horizontalAdvance(str(frame)) + 56
                        for index in indices for span in self.tracks[index] for frame in span[:1]
                    ))
                    chosen = menu.exec_(self.mapToGlobal(box.bottomLeft()))
                    if chosen and chosen.data() < len(self.tracks):
                        self.selected.emit(chosen.data())
                    menu.deleteLater()
                event.accept()
                return
            self._drag = self._hit_track(event.pos())
            if self._drag:
                self._last_delta = 0
                self.selected.emit(self._drag.row)
                self.setCursor(QtCore.Qt.ClosedHandCursor)
                event.accept()
                return
        QtWidgets.QWidget.mousePressEvent(self, event)

    def set_points(self, points, source_fps, maya_fps, photos=None, raw=False):
        self.photos = photos or [None]*len(points)
        self.show_photos = raw or any(self.photos)
        self.setMinimumHeight(128 if self.show_photos else 108)
        order = sorted(range(len(points)), key=lambda i: points[i][1])
        self.card_numbers = {i:n for n,i in enumerate(order,1)}
        self._pose_badges.clear()
        tracks = [((source, source), (destination, destination)) for source, destination in points]
        self._set_tracks(tracks, source_fps, maya_fps)
        self.row_count = len(points)
        self._sync_pulse()

    def _draw(self, p, clip):
        self._pose_badges.clear()
        color = QtGui.QColor
        fill = QtGui.QLinearGradient(0, 0, self.width(), self.height())
        fill.setColorAt(0, color("#242424"))
        fill.setColorAt(1, color("#797979"))
        p.fillRect(self.rect(), fill)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(color(255, 255, 255, 18))
        for x in range(0, self.width() + self.height(), 130):
            h = self.height()
            p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(x, 0), QtCore.QPoint(x + 50, 0),
                                          QtCore.QPoint(x + 50 - h, h), QtCore.QPoint(x - h, h)]))
        self._font(p, 12)
        captions = [(27,"影片","動補來源幀"),(self.height()-27,"Maya","目的幀")]
        if self.show_photos:
            captions.append((self.height()//2,"自訂圖片","動補來源幀"))
        for y, title, caption in captions:
            self._font(p, 10)
            p.setPen(color("#d8bbff" if title == "自訂圖片" else "#eaeff1"))
            p.drawText(QtCore.QRect(0,y-15,self.ORIGIN-4,15), QtCore.Qt.AlignCenter,title)
            p.drawText(QtCore.QRect(0,y,self.ORIGIN-4,15), QtCore.Qt.AlignCenter,caption)
            p.fillRect(self.ORIGIN,y,self.track_width,1,color("#585c60"))
        self._font(p, 12)
        for sec in ticks(self.low, self.high, self.track_width):
            p.fillRect(self._x(sec), 2, 1, self.height()-4, color(180,190,200,20))
        self._draw_playhead(p)
        if self.ruler.preview_frame is not None:
            x = self.ruler.preview_x()
            if abs(x - self.playhead_x()) < 2:
                x += -2 if x > self.width() - 6 else 2
            p.fillRect(x, 0, 2, self.height(), color("#ba78ff"))
        if not self.tracks:
            p.setPen(color("#ededed"))
            p.drawText(self.rect(), QtCore.Qt.AlignCenter, "請新增幀點")
            return
        order = sorted(range(len(self.tracks)), key=lambda i: i == self.active)
        palette = ("#77a69c", "#829bb8", "#a993c5")
        for i in order:
            if self.tracks[i][0][0]<0 and not self.photos[i]:
                continue
            a, b = self._point(i, 0), self._point(i, 1)
            pen = QtGui.QPen(color("#bf91ff" if self.photos[i] else palette[i % len(palette)]), 2)
            if i == self.active:
                p.setPen(QtGui.QPen(color(66,190,255,70), 5))
                p.drawLine(a,b)
                pen = QtGui.QPen(color("#b9f2ff"), 2)
                pen.setDashPattern([5, 4])
                pen.setDashOffset(self.dash_offset())
            p.setPen(pen)
            p.drawLine(a,b)
        for i in order:
            for lane in (0, 1):
                photo = self.photos[i]
                blank = not photo and self.tracks[i][0][0]<0
                if not lane and blank:
                    continue
                pt = self._point(i, lane)
                x, y = pt.x(), pt.y()
                active = i == self.active
                ink = "#77dfff" if active else "#96e5bd"
                if lane and self.destination_conflicts[i]:
                    ink = _CONFLICT_INK
                p.setPen(QtGui.QPen(color(ink), 2))
                p.setBrush(color("#ebfbff" if active else ink))
                if lane:
                    if blank or (photo and not photo.source):
                        p.setBrush(color("#22252a"))
                    p.drawEllipse(pt, 4, 4)
                elif photo:
                    p.setPen(QtGui.QPen(color("#abedff" if active else "#d1a4ff"),1))
                    p.setBrush(color("#704399"))
                    p.drawRoundedRect(QtCore.QRect(x-9,y-7,18,14),2,2)
                    p.drawLine(x-6,y+4,x-1,y-2)
                    p.drawLine(x-1,y-2,x+5,y+4)
                    p.drawEllipse(QtCore.QPoint(x+5,y-3),1,1)
                else:
                    p.drawPolygon(QtGui.QPolygon([pt + QtCore.QPoint(dx,dy)
                                                 for dx,dy in ((0,-5),(5,0),(0,5),(-5,0))]))
        for lane in (0, 1):
            self._draw_pose_labels(p, lane)

    def _draw_pose_labels(self, p, lane):
        self._font(p, 9)
        badge_height = 13
        metrics = p.fontMetrics()
        groups = []
        for index in sorted(range(len(self.tracks)), key=lambda i: self.tracks[i][lane][0]):
            if not lane and (self.photos[index] or self.tracks[index][0][0]<0):
                continue
            indices = [index]
            primary = index
            while True:
                point = self._point(primary, lane)
                text = str(self.tracks[primary][lane][0])
                width = metrics.horizontalAdvance(text) + 6
                extra = f"另 {len(indices)-1} 組"
                total = width + (metrics.horizontalAdvance(extra) + 12 if len(indices) > 1 else 0)
                left = max(0, min(point.x() - width // 2, self.width() - total - 2))
                if not groups or groups[-1][0] + groups[-1][1] + 3 < left:
                    groups.append((left, total, indices, primary, text, width, extra))
                    break
                previous = groups.pop()
                indices = previous[2] + indices
                if primary != self.active:
                    primary = previous[3]
        for left, total, indices, primary, text, width, extra in groups:
            y = self.height() - 20 if lane else 20 - badge_height
            ink = "#77dfff" if primary == self.active else "#96e5bd"
            if lane and self.destination_conflicts[primary]:
                ink = _CONFLICT_INK
            box = QtCore.QRect(left, y, width, badge_height)
            for caption, fill, foreground, members in (
                (text, ink, "#102026", [primary]),
                (extra, "#263d47", "#eefaff", indices),
            ):
                if members is indices:
                    if len(indices) == 1:
                        break
                    box = QtCore.QRect(left + width + 3, y, total - width - 3, badge_height)
                color = QtGui.QColor
                p.setPen(color(ink))
                p.setBrush(color(fill))
                p.drawRoundedRect(box, 3, 3)
                p.setPen(color(foreground))
                p.drawText(box, QtCore.Qt.AlignCenter, caption)
                self._pose_badges.append((box, members, primary))
