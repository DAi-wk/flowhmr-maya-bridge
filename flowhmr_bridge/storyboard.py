"""Vertical source-frame views for raw Blocking."""
from collections import OrderedDict
from bisect import bisect_right
import json
from pathlib import Path
import re

try:
    from PySide6 import QtCore as C, QtWidgets as W, QtGui as G
except ImportError:
    from PySide2 import QtCore as C, QtWidgets as W, QtGui as G
from . import timing
from . import story_effects, story_photos

STYLE = """
QLabel {color:#eee; background:transparent;}
QPushButton,QSpinBox,QComboBox {background:#303030; color:#fff; border:1px solid #595959; border-radius:3px; padding:3px;}
QSpinBox {padding-right:18px;}
QPushButton:hover {border-color:#fff087;}
QSlider::groove:horizontal {height:4px; background:#525252;}
QSlider::sub-page:horizontal {background:#ffe305;}
QSlider::handle:horizontal {width:12px; margin:-5px 0; background:#eee; border-radius:3px;}
QWidget#canvas, QWidget#sheet {background:#191919; color:white; border:none;}
QFrame#row {background:#202020; border:1px solid #424242; border-radius:4px;}

QLabel#number {background:rgba(24,24,24,215); color:white; border:1px solid #555; border-radius:2px; padding:0 1px; font-size:9px; font-weight:bold;}
QPushButton#thumb {background:#101010; border:none; padding:0;}
QPushButton#thumb:hover {background:#454545;}
QPushButton#gold {background:#ffe305; color:#161616; font-weight:bold; padding:3px 9px;}
QLabel#screen {background:#101010; color:#ddd;}
"""


def button(layout, text, fn, gold=False):
    b = W.QPushButton(text)
    b.setAutoDefault(False)
    if gold:
        b.setObjectName("gold")
    b.clicked.connect(lambda: fn())
    layout.addWidget(b)
    return b


def _reset_button(parent, size):
    from .ui import _symbol
    btn = W.QToolButton(parent)
    btn.setObjectName("resetView")
    btn.setIcon(_symbol("refresh"))
    btn.setIconSize(C.QSize(size-7, size-7))
    btn.setFixedSize(size, size)
    btn.setCursor(C.Qt.PointingHandCursor)
    btn.setToolTip("重設此畫面位置及縮放比例（100%）")
    btn.setStyleSheet("""
        QToolButton#resetView {background:rgba(30,30,30,205); border:1px solid #777;
                               border-radius:4px; padding:0; min-width:0; min-height:0;}
        QToolButton#resetView:hover {border-color:#ffe305; background:#444;}
    """)
    return btn


class Thumbnail(W.QWidget):
    """Store framing per card for rows, per viewer for playback."""
    def __init__(self, row=None, field="preview_framing"):
        super().__init__(row)

        self.row = row
        self.field = field
        self.image = None
        self.message = ""
        self.progress = None
        self.wait_tick = C.QTimer(self)
        self.wait_tick.setInterval(60)
        self.wait_tick.timeout.connect(self.update)
        self.press = None
        self.setCursor(C.Qt.OpenHandCursor)
        self.setToolTip("在左上角百分比上滾動縮放 · 左鍵拖曳平移 · 雙擊重設")
        self.reset_button = _reset_button(self, 16 if row is not None else 22)
        self.reset_button.clicked.connect(self.reset_view)
        self.reset_button.hide()

    def resizeEvent(self,event):
        if self.reset_button is not None:
            self.reset_button.move(self.width()-self.reset_button.width()-3,3)
        super().resizeEvent(event)

    @property
    def owner(self):
        return self.row.card if self.row is not None else self

    def reset_view(self):
        self.press = None
        setattr(self.owner,self.field,(1.,0.,0.))
        if self.row is not None:
            self.row.board.queue_history()
        self.update()

    def show_image(self, image, message="", progress=None):
        self.image = image if image is not None and not image.isNull() else None
        self.progress = progress
        if progress == 0 and self.isVisible():
            if not self.wait_tick.isActive():
                self.wait_tick.start()
        else:
            self.wait_tick.stop()
        if self.reset_button is not None:
            self.reset_button.setVisible(self.image is not None)
        self.message = message
        self.update()

    def hideEvent(self, event):
        self.wait_tick.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        if self.progress == 0:
            self.wait_tick.start()
        super().showEvent(event)

    def enterEvent(self,event):
        self.update()

    def leaveEvent(self,event):
        self.update()

    def framing(self):
        z, x, y = getattr(self.owner, self.field, (1., 0., 0.))
        factor = self.column_scale()
        return z * factor, x * factor, y * factor

    def column_scale(self):
        if self.row is None:
            return 1.
        return self.row.board.image_sliders[self.field].value() / 100.

    def dimensions(self, zoom):
        w, h = self.image.width(), self.image.height()
        scale = zoom * min(self.width()/w, self.height()/h)
        return w*scale, h*scale

    def limit(self, zoom, offset):
        w, h = self.dimensions(zoom)
        def clamp(x, size, span):
            edge = (size+span)/2 - min(16, size/2, span/2)
            return max(-edge, min(edge, x))
        return C.QPointF(clamp(offset.x(), self.width(), w), clamp(offset.y(), self.height(), h))

    def offset(self):
        z, x, y = self.framing()
        return self.limit(z, C.QPointF(x*self.width(), y*self.height()))

    def save(self, zoom, pos):
        pos = self.limit(zoom, pos)
        factor = self.column_scale()
        setattr(self.owner, self.field, (zoom/factor, pos.x()/max(1,self.width())/factor,
                                         pos.y()/max(1,self.height())/factor))
        if self.row is not None:
            self.row.board.queue_history()
        self.update()

    _zoom_badge = C.QRect(3, 3, 46, 19)

    def wheelEvent(self, event):
        point = event.position() if hasattr(event, "position") else event.posF()
        if (not self.image or event.modifiers() & C.Qt.ShiftModifier
                or not self._zoom_badge.contains(point.toPoint())):
            event.ignore()
            if self.row is not None:
                self.row.board.scroll.verticalScrollBar().event(event)
            return
        old = self.framing()[0]
        steps = max(-10,min(10,event.angleDelta().y()/120))
        factor = self.column_scale()
        zoom = min(5.*factor,max(.25*factor,old*1.1**steps))
        self.save(zoom, self.offset() * (zoom / old))
        event.accept()

    def mousePressEvent(self,event):
        if event.button()==C.Qt.LeftButton:
            self.press = event.pos()
            self.origin = self.offset() if self.image else None
            self.dragging = False
            self.setCursor(C.Qt.ClosedHandCursor)

    def mouseMoveEvent(self,event):
        if self.press is None or self.origin is None or not self.image:
            return
        delta = event.pos()-self.press
        if self.dragging or delta.manhattanLength()>=4:
            self.dragging = True
            self.save(self.framing()[0],self.origin+C.QPointF(delta))

    def mouseReleaseEvent(self,event):
        self.setCursor(C.Qt.OpenHandCursor)
        if self.row is not None and self.press is not None and not self.dragging:
            self.row.choose()
        self.press = None

    def mouseDoubleClickEvent(self,event):
        if event.button()==C.Qt.LeftButton:
            self.reset_view()

    def paintEvent(self,event):
        p = G.QPainter(self)
        p.fillRect(self.rect(),G.QColor("#101010"))
        p.setPen(C.Qt.white)
        if self.image and not self.image.isNull():
            zoom = self.framing()[0]
            target = C.QRectF(0,0,*self.dimensions(zoom))
            target.moveCenter(C.QRectF(self.rect()).center()+self.offset())
            p.setRenderHint(G.QPainter.SmoothPixmapTransform)
            p.drawPixmap(target,self.image,C.QRectF(self.image.rect()))
            if self.underMouse() or self.press is not None:
                badge = self._zoom_badge
                p.fillRect(badge,G.QColor(0,0,0,185))
                p.drawText(badge,C.Qt.AlignCenter,f"{zoom:.0%}")
        elif self.progress is not None:
            width = max(12, min(220, self.width()-24))
            x, y = (self.width()-width)//2, self.height()//2+7
            label = self.message + (f" {self.progress}%" if self.progress else "")
            font = p.font()
            font.setPixelSize(11 if self.row else 13)
            p.setFont(font)
            p.drawText(C.QRect(0,y-24,self.width(),20),C.Qt.AlignCenter,label)
            p.setPen(C.Qt.NoPen)
            p.setBrush(G.QColor("#39383e"))
            p.drawRoundedRect(C.QRectF(x,y,width,5),2,2)
            if self.progress:
                length = max(3, width*self.progress/100)
            else:
                length = width*.25
                x += (width-length)*abs(C.QTime.currentTime().msecsSinceStartOfDay()%1800-900)/900
            p.setBrush(G.QColor("#ffe305"))
            p.drawRoundedRect(C.QRectF(x,y,length,5),2,2)
        else:
            p.drawText(self.rect(),C.Qt.AlignCenter,self.message)
        if self.field == "story_video_view" and self.underMouse() and self.isEnabled():
            p.setBrush(C.Qt.NoBrush)
            p.setPen(G.QPen(G.QColor("#bf92ff"), 2))
            p.drawRect(self.rect().adjusted(1,1,-1,-1))
            if story_photos.clipboard_has_image() and self.press is None:
                font = p.font()
                font.setPixelSize(10)
                p.setFont(font)
                text = "Ctrl+V 貼上圖片"
                width = p.fontMetrics().horizontalAdvance(text) + 6
                x = max(3, self.width()-width-23)
                if x < self._zoom_badge.right() and self.image:
                    text = "Ctrl+V"
                    width = p.fontMetrics().horizontalAdvance(text) + 6
                    x = max(3, self.width()-width-23)
                box = C.QRect(x,3,width,15)
                p.fillRect(box,G.QColor("#6736a1"))
                p.setPen(C.Qt.white)
                p.drawText(box,C.Qt.AlignCenter,text)
        p.end()


def draw_selection_border(widget, timeline):
    painter = G.QPainter(widget)
    painter.setRenderHint(G.QPainter.Antialiasing)
    border = C.QRectF(widget.rect()).adjusted(2.5, 1, -1.5, -1)
    painter.setPen(G.QPen(G.QColor("#e7f7ff"), 1.5))
    painter.drawRoundedRect(border, 4, 4)
    pen = G.QPen(G.QColor("#008acf"), 1.5)
    pen.setDashPattern([5, 4])
    pen.setDashOffset(timeline.dash_offset())
    painter.setPen(pen)
    painter.drawRoundedRect(border, 4, 4)
    painter.end()


_SCENE_WIDTH, _CARD_WIDTH = 9, 7


class _FrameBadge(W.QLabel):
    def sizeHint(self):
        size = super().sizeHint()
        font = self.font()
        font.setPixelSize(6)
        metrics = G.QFontMetrics(font)
        base_width = round((metrics.horizontalAdvance(self.text()) + 7) * 1.2)
        base_height = round((metrics.height() + 2) * 1.2)
        return size.expandedTo(C.QSize(round(base_width * 1.3), round(base_height * 1.3)))


class Row(W.QFrame):
    """Recycled row. Store custom scene labels on their blocking cards."""
    def __init__(self, board):
        super().__init__(board.canvas)
        self.setObjectName("row")
        self.board = board
        self.card = None
        board.editor.timeline.dashAdvanced.connect(self.advance_border)
        self.number = None
        layout = W.QHBoxLayout(self)
        layout.setContentsMargins(0,4,8,4)
        layout.setSpacing(0)
        self.scene = W.QLineEdit()
        self.scene.setFixedWidth(_SCENE_WIDTH)
        # Offset QLineEdit's built-in horizontal inset for the narrow frame.
        self.scene.setTextMargins(-2, 0, -2, 0)
        self.scene.setAlignment(C.Qt.AlignCenter)
        self.scene.setAccessibleName("幕")
        self.scene.setToolTip("輸入幕號，清空後恢復自動編號")
        self.scene.setStyleSheet("QLineEdit {font-size:10px;background:#303030;color:white;border:1px solid #595959;border-radius:3px;padding:3px 0;} QLineEdit:focus {border-color:#ffe305;}")
        self.scene.textEdited.connect(self.edit_scene)
        self.scene.textChanged.connect(self._fit_scene)
        self.scene.editingFinished.connect(self.finish_scene)
        layout.addWidget(self.scene)
        self.order = W.QLabel()
        self.order.setStyleSheet("font-size:10px;")
        self.order.setFixedWidth(_CARD_WIDTH)
        self.order.setAlignment(C.Qt.AlignCenter)
        layout.addWidget(self.order)
        self.thumb = Thumbnail(self,"story_video_view")
        self.thumb.setToolTip("滑鼠停在此處，Ctrl+V 貼上截圖，Ctrl+Z 還原貼上。\n" + self.thumb.toolTip())
        self.hmr = Thumbnail(self,"story_actor_view")
        for view in (self.thumb,self.hmr):
            if view is self.hmr:
                layout.addSpacing(6)
            layout.addWidget(view)
            view.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Expanding)
            layout.setStretchFactor(view,1)
            badge = _FrameBadge(view)
            badge.setAlignment(C.Qt.AlignCenter)
            badge.setObjectName("number")
            badge.setAttribute(C.Qt.WA_TransparentForMouseEvents)
            overlay = W.QVBoxLayout(view)
            overlay.setContentsMargins(4,0,4,4)
            overlay.addWidget(badge,0,C.Qt.AlignLeft | C.Qt.AlignBottom)
            view.frame_label = badge
        self.photo_button = W.QPushButton("自訂照片", self.thumb)
        self.photo_button.setStyleSheet(
            "QPushButton{background:rgba(75,47,115,230);color:white;font-size:10px;"
            "padding:0 3px;border:1px solid #b397df;} QPushButton:hover{background:#7750af;}")
        self.photo_button.setFixedHeight(17)
        self.photo_button.clicked.connect(lambda: board.photos.menu(self.card,self.photo_button))
        self.thumb.layout().setSpacing(2)
        self.thumb.layout().insertStretch(0)
        self.thumb.layout().insertWidget(1,self.photo_button,0,C.Qt.AlignLeft)
        self.scene.installEventFilter(self)

    def eventFilter(self,obj,event):
        if event.type() == C.QEvent.MouseButtonPress and self.card is not None:
            self.choose()
        return super().eventFilter(obj,event)

    def paintEvent(self,event):
        super().paintEvent(event)
        if self.card is self.board.editor.active:
            draw_selection_border(self, self.board.editor.timeline)

    def advance_border(self):
        if self.isVisible() and self.card is self.board.editor.active:
            self.update()

    def choose(self):
        self.board.editor.select(self.card)

    def mousePressEvent(self,event):
        self.choose()

    def _fit_scene(self, text):
        width = self.scene.fontMetrics().horizontalAdvance(text) + 3
        self.scene.setFixedWidth(max(_SCENE_WIDTH, min(40, width)))

    def edit_scene(self,text):
        self.card.story_scene = text.strip()
        self.board.queue_history()

    def finish_scene(self):
        self.scene.setText(getattr(self.card,"story_scene","") or self.order.text())

    def display(self,card,index):
        changed = getattr(self,"card",None) is not card
        if changed:
            self.thumb.press = self.hmr.press = None
        if changed and self.scene.hasFocus():
            self.board.scroll.setFocus()
        self.card = card
        self.order.setText(str(index))
        self.order.setFixedWidth(max(_CARD_WIDTH, self.order.sizeHint().width()))
        if changed or not self.scene.hasFocus():
            self.finish_scene()
        self.number = story_photos.source_key(card)
        p = card.photo
        self.photo_button.setText("照片設定 ▾" if p else "自訂照片")
        self.photo_button.setAccessibleName(f"第 {index} 卡照片來源")
        self.photo_button.setToolTip(str(p.path) if p else "選擇一張單人全身照")
        label = self.thumb.frame_label
        if p:
            width = max(48,self.thumb.width()-9)
            label.setMaximumWidth(width)
            text = label.fontMetrics().elidedText(p.path.name, C.Qt.ElideMiddle, max(18,width-34))
            label.setText("自訂:"+text)
        else:
            label.setMaximumWidth(16777215)
            label.setText("—" if self.number == -1 else str(self.number))
        self.hmr.frame_label.setText(str(card.destination.value()))
        self.update()
        self.show()


class _SheetWindow(W.QWidget):
    docking = C.Signal()

    def closeEvent(self, event):
        self.docking.emit()
        super().closeEvent(event)


class Board(W.QPushButton):
    modeChanged = C.Signal(bool)
    sheetDetached = C.Signal(bool)

    def sizeHint(self):
        metrics = self.fontMetrics()
        return C.QSize(max(84, metrics.horizontalAdvance(self.text()) + 28),
                       max(24, metrics.height() + 6))

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, event):
        # Draw the label last, outside Maya's stylesheet padding and overlays.
        p = G.QPainter(self)
        p.setRenderHint(G.QPainter.Antialiasing)
        box = C.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fill = "#5b21b6" if self.isDown() else "#8550df" if self.underMouse() else "#7638cf"
        p.setBrush(G.QColor(fill if self.isEnabled() else "#aaa"))
        p.setPen(G.QColor("#fff" if self.hasFocus() else "#262626"))
        p.drawRoundedRect(box, box.height()/2, box.height()/2)
        p.setPen(G.QColor("#ffffff" if self.isEnabled() else "#414141"))
        p.drawText(self.rect(), C.Qt.AlignCenter, self.text())
        p.end()

    def __init__(self, editor, history_icon=None):
        super().__init__("進階分鏡設定",editor)
        self.setObjectName("storyboardAction")
        self.setStyleSheet("QPushButton#storyboardAction {font-weight:bold; padding:0; border:none; background:transparent;}")
        self.setSizePolicy(W.QSizePolicy.Fixed, W.QSizePolicy.Fixed)
        self.clicked.connect(self.expand)
        self.setEnabled(False)
        self.editor = editor
        self.photos = story_photos.PhotoController(self)
        self.key = self.process = None
        self.cache = OrderedDict()
        self.busy = False
        self.frame = 0
        self.preview_card = None
        self.seq = []
        self.hold = C.QElapsedTimer()
        self._destinations = ()
        self._position = None
        self.editor.timeline.ruler.previewSeek.connect(self.seek_preview)
        self.rows = []
        self.visible_tiles = []
        self.sheet = W.QWidget(editor)
        self._sheet_window = None
        self.sheet.hide()
        self.sheet.setAttribute(C.Qt.WA_StyledBackground)
        self.sheet.setObjectName("sheet")
        self.sheet.setStyleSheet(STYLE)
        self.shots = OrderedDict()
        self.effects_panel = None
        self.effects = story_effects.load_settings()
        self.profiles = {k: json.dumps(v,sort_keys=True) for k,v in self.effects.items()}
        self.effect_timer = C.QTimer(self)
        self.effect_timer.setSingleShot(True)
        self.effect_timer.timeout.connect(self.capture_next)
        self.capture_timer = C.QTimer(self)
        self.capture_timer.setSingleShot(True)
        self.capture_timer.timeout.connect(self.capture_next)
        self.renderer = None
        self.pending = None
        self.render_error = ""
        layout = W.QHBoxLayout(self.sheet)
        layout.setContentsMargins(0,0,0,0)
        self.left = W.QWidget()
        layout.addWidget(self.left,1)
        col = W.QVBoxLayout(self.left)
        col.setContentsMargins(0,0,0,0)
        head = W.QHBoxLayout()
        head.setContentsMargins(2,0,2,0)
        col.addLayout(head)
        refresh = button(head,"更新角色",self.refresh_shots)
        refresh.setStyleSheet("font-size:9px; padding:0 3px;")
        draft = button(head,"草稿 ▾",lambda: self.photos.draft_menu(draft))
        draft.setStyleSheet("font-size:9px; padding:0 3px;")
        draft.setFixedHeight(13)
        draft.setToolTip("儲存或讀取分鏡草稿，照片需保留在原路徑")
        self.fast_photos = W.QCheckBox("快速")
        self.fast_photos.setChecked(True)
        self.fast_photos.setStyleSheet("QCheckBox {color:#e2d0ff;font-size:10px;spacing:2px;}")
        self.fast_photos.setToolTip("新照片取 5 幀辨識，手指等細節可能有差異。取消勾選使用完整 30 幀。已有照片可從照片設定重算。")
        head.addWidget(self.fast_photos)
        zoom_label = W.QLabel("總分鏡表大小")
        zoom_label.setStyleSheet("font-size:9px;")
        head.addWidget(zoom_label)
        self.zoom = W.QSlider(C.Qt.Horizontal)
        self.zoom.setStyleSheet("QSlider::handle:horizontal {width:10px; margin:-3px 0;}")
        self.zoom.setRange(78,215)
        default_height = 118 - 14
        self.zoom.setValue(14 + round(default_height * 1.30))
        head.addWidget(self.zoom,1)
        self.zoom_percent = W.QLabel(f"{(self.zoom.value()-14)/default_height:.0%}")
        self.zoom_percent.setAlignment(C.Qt.AlignCenter)
        self.zoom_percent.setStyleSheet("font-size:9px;")
        for control in (refresh, zoom_label, self.zoom, self.zoom_percent):
            control.setFixedHeight(13)
        self.zoom_percent.setMinimumWidth(self.zoom_percent.fontMetrics().horizontalAdvance("888%") + 8)
        head.addWidget(self.zoom_percent)
        self.zoom.valueChanged.connect(
            lambda height: self.zoom_percent.setText(f"{(height-14)/default_height:.0%}"))
        self.image_sliders = {}
        sizes = W.QHBoxLayout()
        sizes.setSpacing(6)
        col.addLayout(sizes)
        columns = (("story_video_view", "動捕原片"), ("story_actor_view", "FlowHMR 角色"))
        for field, title in columns:
            group = W.QHBoxLayout()
            group.setSpacing(2)
            sizes.addLayout(group, 1)
            caption = W.QLabel("圖片大小")
            slider = W.QSlider(C.Qt.Horizontal)
            self.image_sliders[field] = slider
            slider.setAccessibleName(title + "圖片大小")
            slider.setRange(25, 300)
            slider.setValue(100)
            slider.setStyleSheet(self.zoom.styleSheet())
            percent = W.QLabel("100%")
            for widget in (caption, slider, percent):
                widget.setFixedHeight(13)
                if widget is not slider:
                    widget.setStyleSheet("font-size:9px;")
                group.addWidget(widget, int(widget is slider))
            percent.ensurePolished()
            percent.setFixedWidth(percent.fontMetrics().horizontalAdvance("300%") + 2)
            slider.valueChanged.connect(lambda value, label=percent: label.setText(f"{value}%"))
            slider.valueChanged.connect(self._refresh_image_sizes)
        labels = W.QHBoxLayout()
        labels.setSpacing(0)
        col.addLayout(labels)
        for name,width in (("幕",_SCENE_WIDTH),("卡",_CARD_WIDTH)):
            header = W.QLabel(name)
            header.setStyleSheet("font-size:10px;")
            header.setFixedWidth(10)
            header.setAlignment(C.Qt.AlignCenter)
            labels.addWidget(header)
        for field, title in columns:
            group = W.QHBoxLayout()
            group.setSpacing(3)
            labels.addLayout(group, 1)
            group.addStretch()
            group.addWidget(W.QLabel(title))
            reset = _reset_button(self.left, 18)
            reset.setAccessibleName(f"重設{title}整欄")
            reset.setToolTip(f"重設所有{title}的位置與縮放（100%）")
            reset.clicked.connect(lambda checked=False, key=field: self._reset_column(key))
            group.addWidget(reset)
            group.addStretch()
        self.scroll = W.QScrollArea()
        self.scroll.setFrameShape(W.QFrame.NoFrame)
        self.scroll.viewport().setStyleSheet("background-color:#191919;")
        self.scroll.setHorizontalScrollBarPolicy(C.Qt.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(C.Qt.ScrollBarAlwaysOn)
        right_margin = 8 + self.scroll.verticalScrollBar().sizeHint().width()
        labels.setContentsMargins(0,0,right_margin,0)
        sizes.setContentsMargins(_SCENE_WIDTH + _CARD_WIDTH,0,right_margin,0)
        self.scroll.setMinimumSize(320,160)
        self.empty = W.QLabel("尚無幀點，請在主面板按「新增幀點」。")
        self.empty.setAlignment(C.Qt.AlignCenter)
        col.addWidget(self.empty,1)
        self.canvas = W.QWidget()
        self.canvas.setObjectName("canvas")
        self.scroll.setWidget(self.canvas)
        col.addWidget(self.scroll,1)
        self.scroll.verticalScrollBar().valueChanged.connect(self.populate)
        self.feedback = W.QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.hide()
        col.addWidget(self.feedback)
        # The editor places the preview above the timeline, outside the list.
        self.right = W.QWidget(editor)
        self.right.setObjectName("storyPreview")
        self.right.setStyleSheet(STYLE + "QWidget#storyPreview {background:#191919;}")
        self.right.setAttribute(C.Qt.WA_StyledBackground)
        self.right.hide()
        side = W.QVBoxLayout(self.right)
        side.setContentsMargins(6,8,6,4)
        self.title = W.QLabel("分鏡畫面預覽")
        self.title.setAlignment(C.Qt.AlignCenter)
        title_row = W.QHBoxLayout()
        title_row.addStretch(1)
        title_row.addWidget(self.title)
        self.card_counter = W.QLabel("0 / 0 卡")
        self.card_counter.setAlignment(C.Qt.AlignLeft | C.Qt.AlignVCenter)
        self.card_counter.setStyleSheet("color:#ffe305; font-weight:bold;")
        title_row.addWidget(self.card_counter)
        title_row.addStretch(1)
        self.screen = Thumbnail()
        self.screen.setObjectName("screen")
        self.screen.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Ignored)
        self.actor_view = Thumbnail()
        self.actor_view.setObjectName("screen")
        self.actor_view.setSizePolicy(W.QSizePolicy.Ignored,W.QSizePolicy.Ignored)
        views = W.QGridLayout()
        views.setRowStretch(1,1)
        views.setHorizontalSpacing(5)
        for i,(name,view) in enumerate((("動捕原片",self.screen),("FlowHMR 角色",self.actor_view))):
            view.setMinimumSize(130,130)
            if view is self.actor_view:
                header = W.QHBoxLayout()
                header.setSpacing(5)
                header.addStretch()
                header.addWidget(W.QLabel(name))
                self.effects_button = button(header,"渲染效果設定",self.open_effects)
                self.effects_button.setStyleSheet("font-size:10px; padding:1px 4px;")
                header.addStretch()
                self.history_buttons = []
                for delta, name, icon in ((-1, "復原", W.QStyle.SP_ArrowBack),
                                          (1, "取消復原", W.QStyle.SP_ArrowForward)):
                    tool = W.QPushButton()
                    tool.setIcon(history_icon("previous" if delta < 0 else "next")
                                 if history_icon else tool.style().standardIcon(icon))
                    tool.setIconSize(C.QSize(17, 16))
                    tool.setStyleSheet("QPushButton {padding:1px;} QPushButton:disabled {background:#212121;}")
                    tool.setAccessibleName(name)
                    tool.setToolTip(name + "分鏡操作")
                    tool.setFixedSize(30, 22)
                    tool.setEnabled(False)
                    tool.clicked.connect(lambda checked=False, d=delta: self.step_history(d))
                    self.history_buttons.append(tool)
                    header.addWidget(tool)
                views.addLayout(header,0,i)
            else:
                self.source_title = W.QLabel(name)
                self.detach_button = W.QPushButton("分離分鏡表視窗")
                self.detach_button.setStyleSheet("font-size:10px; padding:1px 4px;")
                self.detach_button.clicked.connect(self.toggle_sheet)
                source_header = W.QHBoxLayout()
                source_header.setSpacing(5)
                source_header.addWidget(self.detach_button)
                source_header.addStretch()
                source_header.addWidget(self.source_title)
                source_header.addStretch()
                source_header.addSpacerItem(W.QSpacerItem(
                    self.detach_button.sizeHint().width(), 0, W.QSizePolicy.Maximum, W.QSizePolicy.Minimum))
                views.addLayout(source_header,0,i)
            views.addWidget(view,1,i)
            views.setColumnStretch(i,1)
        side.addLayout(views,1)
        side.addLayout(title_row)
        self.slider = W.QSlider(C.Qt.Horizontal)
        side.addWidget(self.slider)
        speed = W.QHBoxLayout()
        speed.setSpacing(3)
        self.speed_mode = W.QComboBox()
        self.speed_mode.setAccessibleName("播放速度")
        self.speed_mode.addItems(["每卡固定秒數", "依 Maya 幀距"])
        self.speed_mode.setToolTip("依 Maya 幀距：依目的幀和場景幀率播放分鏡，不移動 Maya 時間軸。")
        speed.addWidget(self.speed_mode)
        self.seconds = W.QDoubleSpinBox()
        self.seconds.setAccessibleName("每卡停留秒數")
        self.seconds.setRange(0.01, 3600)
        self.seconds.setDecimals(2)
        self.seconds.setSingleStep(0.1)
        self.seconds.setValue(1.0)
        self.seconds.setSuffix(" 秒")
        self.seconds.setKeyboardTracking(False)
        self.seconds.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
        self.seconds.setMinimumWidth(85)
        self.seconds.setStyleSheet("QDoubleSpinBox {background:#303030;color:white;border:1px solid #595959;padding:3px 20px 3px 6px;}")
        speed.addWidget(self.seconds)
        self.speed_mode.currentIndexChanged.connect(lambda i:self.seconds.setEnabled(i==0))
        self.speed_mode.setCurrentIndex(1)
        play = W.QHBoxLayout()
        play.setSpacing(4)
        side.addLayout(play)
        self.transport = [
            button(play,"第一卡",lambda:self.pick(0)),
            button(play,"上一卡",lambda:self.jump(-1)),
            button(play,"播放",self.play_pause,True),
            button(play,"下一卡",lambda:self.jump(1)),
            button(play,"最後一卡",lambda:self.pick(len(self.seq)-1))]
        self.play = self.transport[2]
        self.loop_play = W.QCheckBox("循環播放")
        self.loop_play.setToolTip("分鏡預覽播完後自動從頭播放，不移動 Maya 時間軸。")
        play.insertWidget(3, self.loop_play)
        play.insertLayout(4, speed)
        for control in self.transport:
            play.setStretchFactor(control, 1)
        self.timer = C.QTimer(self)
        self._history = []
        self._job_histories = {}
        self._index = -1
        self._restoring = False
        self._record = C.QTimer(self)
        self._record.setSingleShot(True)
        self._record.timeout.connect(self._commit_history)
        for slider in [self.zoom, *self.image_sliders.values()]:
            slider.valueChanged.connect(self.queue_history)
        for combo in (editor.method, editor.tangent):
            combo.currentIndexChanged.connect(self.queue_history)
        self.timer.setTimerType(C.Qt.PreciseTimer)
        self.speed_mode.currentIndexChanged.connect(self._change_clock)
        self.timer.timeout.connect(self.tick)
        self.slider.valueChanged.connect(self.pick)
        self.zoom.valueChanged.connect(self.render)
        self.scroll.viewport().installEventFilter(self)
        self.screen.installEventFilter(self)

    def queue_history(self, *_):
        if self._history and not self._restoring and not self.sheet.isHidden():
            self._record.start(0)

    def _snapshot(self):
        default = (1., 0., 0.)
        rows = []
        for card in self.editor.cards:
            if not hasattr(card, "_story_id"):
                card._story_id = object()
            rows.append((card._story_id, card.source.value(), card.destination.value(),
                         getattr(card, "story_scene", ""), card.photo,
                         getattr(card, "video_views", (default, default)),
                         tuple(getattr(card, field, default) for field in self.image_sliders),
                         tuple(getattr(card, "paste_history", ()))))
        return (rows, self.editor.method.currentIndex(), self.editor.tangent.currentIndex(),
                tuple(s.value() for s in [self.zoom, *self.image_sliders.values()]))

    def _history_state(self):
        self.history_buttons[0].setEnabled(self._index > 0)
        self.history_buttons[1].setEnabled(self._index + 1 < len(self._history))

    def _commit_history(self, force=False):
        self._record.stop()
        if self._restoring or self.sheet.isHidden():
            return
        if not force and C.Qt.LeftButton & W.QApplication.mouseButtons():
            self._record.start(40)
            return
        state = self._snapshot()
        if not self._history or state != self._history[self._index]:
            del self._history[self._index+1:]
            self._history.append(state)
            self._history = self._history[-101:]
            self._index = len(self._history)-1
        self._history_state()

    def step_history(self, delta):
        self._commit_history(True)
        index = self._index + delta
        if not 0 <= index < len(self._history):
            return
        self.stop_play()
        self._restoring = True
        try:
            rows, method, tangent, scales = self._history[index]
            editor = self.editor
            active = editor.active
            # Reuse surviving cards so background photo requests keep their targets.
            old = {c._story_id:c for c in editor.cards}
            restored = []
            for uid, src, dest, scene, photo, saved, views, pastes in rows:
                card = old.pop(uid, None)
                if card is None:
                    card = editor.insert_point(src, dest, refresh=False)
                    card._story_id = uid
                for field, value in ((card.source, src), (card.destination, dest)):
                    with C.QSignalBlocker(field):
                        field.setValue(value)
                card.story_scene, card.photo, card.video_views = scene, photo, saved
                card.paste_history = list(pastes)
                for field, value in zip(self.image_sliders, views):
                    setattr(card, field, value)
                restored.append(card)
            for card in old.values():
                editor.stack.removeWidget(card)
                card.hide()
                card.deleteLater()
            editor.cards[:] = restored
            for card in restored:
                self.photos.reconnect(card)
            if active in restored:
                editor.active = active
            editor.method.setCurrentIndex(method)
            editor.tangent.setCurrentIndex(tangent)
            for slider, value in zip([self.zoom, *self.image_sliders.values()], scales):
                slider.setValue(value)
            editor.refresh()
            self.render(follow_selection=False)
            self._index = index
        finally:
            self._restoring = False
            self._history_state()

    def eventFilter(self,obj,event):
        if event.type()==C.QEvent.Resize:
            C.QTimer.singleShot(0,self.render)
        return super().eventFilter(obj,event)

    def _set_feedback(self, text):
        self.feedback.setText(text)
        self.feedback.setVisible(bool(text))

    def stop_play(self):
        self.timer.stop()
        self.play.setText("播放")

    def _change_clock(self, timed):
        self.stop_play()
        self.hold.invalidate()
        if timed:
            self._set_position(None)
        elif self.seq:
            self.pick(self.seq.index(self.preview_card) if self.preview_card in self.seq else 0)
        self.render(follow_selection=False)

    def play_pause(self):
        timed = self.speed_mode.currentIndex()
        if self.timer.isActive() or not self.seq or (not timed and len(self.seq)<2):
            self.stop_play()
            return
        if timed:
            low, high = self.editor.timeline.bounds
            if self._position is None or self._position >= high:
                self._advance_to(low)
        elif self.preview_card is self.seq[-1]:
            self.pick(0)
        self.hold.invalidate()
        self.timer.start(16)
        self.play.setText("暫停")

    def _set_position(self, frame):
        self._position = frame
        self.editor.timeline.ruler.set_preview(frame)

    def seek_preview(self, frame):
        if self.sheet.isHidden() or not self._destinations:
            return
        self.stop_play()
        self.hold.invalidate()
        self._advance_to(frame)

    def _advance_to(self, frame, *, loop=False):
        times = self._destinations
        low, high = self.editor.timeline.bounds if self.speed_mode.currentIndex() else (times[0], times[-1])
        if loop:
            # Include the final frame and carry timer overshoot into the next pass.
            frame = low + (frame - low) % (high - low + 1)
        frame = min(high, max(low, frame))
        self._set_position(frame)
        index = bisect_right(times, frame) - 1
        card = self.seq[index] if index >= 0 else None
        if card is not self.preview_card:
            self.preview_card = card
            self.render(follow_selection=False)
        if frame >= high and not loop:
            self.stop_play()

    def tick(self):
        if not self.seq or (not self.speed_mode.currentIndex() and self.preview_card not in self.seq):
            self.stop_play()
            return
        if self.speed_mode.currentIndex():
            # Keep a single elapsed clock across cards, even when rendering is slow.
            if not self.hold.isValid():
                self._origin_frame = self._position
                self.hold.start()
            self._advance_to(self._origin_frame + self.hold.elapsed() * self.playback_fps / 1000,
                             loop=self.loop_play.isChecked())
            return
        if self.is_video(self.frame) and self.process and (
                self.frame not in self.cache or ((self.frame,self.profiles["preview"]) not in self.shots and not self.render_error)):
            return
        if not self.hold.isValid():
            self._origin_frame = self._position
            self.hold.start()
        i = self.seq.index(self.preview_card)
        last = i == len(self.seq)-1
        duration = self.seconds.value()
        elapsed = self.hold.elapsed() / 1000
        if not last:
            start, end = self._destinations[i:i+2]
            position = self._origin_frame + (end - start) * elapsed / duration
            if position < end:
                self._set_position(position)
                return
            self.jump(1)
        elif elapsed >= duration:
            if self.loop_play.isChecked():
                self.pick(0)
            else:
                self.stop_play()

    def toggle_sheet(self):
        if self._sheet_window is not None:
            self._sheet_window.close()
            return
        if self.sheet.isHidden():
            return
        self._sheet_sizes = self.editor.columns.sizes()
        origin = self.sheet.mapToGlobal(C.QPoint(0, 0))
        size = self.sheet.size()
        window = _SheetWindow(self.right, C.Qt.Window)
        self._sheet_window = window
        window.setWindowTitle("FlowHMR 分鏡表")
        window.setAttribute(C.Qt.WA_DeleteOnClose)
        window.docking.connect(self._dock_sheet)
        layout = W.QVBoxLayout(window)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.sheet)
        self.sheet.show()
        self.sheetDetached.emit(True)
        window.resize(size)
        screen = W.QApplication.screenAt(origin)
        if screen:
            area = screen.availableGeometry()
            window.resize(size.boundedTo(area.size() - C.QSize(16, 48)))
            origin.setX(max(area.left(), min(origin.x(), area.right() - window.width() - 8)))
            origin.setY(max(area.top(), min(origin.y(), area.bottom() - window.height() - 40)))
        window.move(origin)
        self.detach_button.setText("接回分鏡表視窗")
        window.show()
        window.raise_()

    def _dock_sheet(self):
        columns = self.editor.columns
        self.sheetDetached.emit(False)
        self._sheet_window.layout().removeWidget(self.sheet)
        columns.insertWidget(0, self.sheet)
        columns.setStretchFactor(0, 0)
        columns.setStretchFactor(1, 1)
        columns.handle(1).setToolTip("左右拖曳調整分鏡表寬度。")
        self.sheet.show()
        columns.setSizes(self._sheet_sizes)
        self._sheet_window = None
        self.detach_button.setText("分離分鏡表視窗")

    def leave_mode(self):
        if self._sheet_window is not None:
            self._sheet_window.close()
        if not self.sheet.isHidden():
            self._commit_history(True)
        self._record.stop()
        self._set_position(None)
        self.photos.retire()
        W.QApplication.instance().removeEventFilter(self.photos)
        if self.effects_panel:
            self.effects_panel.close()
        self.effect_timer.stop()
        self.stop_play()
        if not self.sheet.isHidden():
            self.right.hide()
            self.sheet.hide()
            self.setText("進階分鏡設定")
            self.modeChanged.emit(False)
        self.release()

    def release(self):
        proc,self.process = self.process,None
        if proc:
            proc.kill()
            proc.deleteLater()
        self.close_renderer()
        self.capture_timer.stop()
        self.shots.clear()
        self.cache.clear()
        self.busy = False

    def shutdown(self):
        self.leave_mode()
        self._job_histories.clear()
        self._history.clear()
        self._index = -1
        self._history_state()
        self.key = None

    def bind(self,root,job,fps):
        # Keep the current local clip available through a transient poll failure.
        if not self.sheet.isHidden() and self.key and not job:
            return
        count = (job or {}).get("frames")
        valid = job and job.get("usable") and isinstance(count,int) and count>0
        key = (root,job["id"],count,fps,job.get("finished")) if valid else None
        self.setEnabled(bool(key))
        self.setToolTip("切換分鏡模式" if valid else "請先在原始動作模式選擇已完成的單人任務")
        if key==self.key:
            return
        # Changing bake mode can temporarily unbind the current clip.
        self.leave_mode()
        if self.key and self._history:
            self._job_histories[self.key[:2]] = (self._history, self._index)
        self._history, self._index = self._job_histories.pop(key[:2], ([], -1)) if key else ([], -1)
        self._history_state()
        self.key = None
        if not key:
            return
        self.key = key
        self.fps = fps
        self.frame = 0
        self._set_feedback("")
        self.feedback.setToolTip("")
        for view in (self.screen,self.actor_view):
            view.reset_view()
            view.show_image(None)
        self.preview_card = self.editor.active
        self.render()

    def start_reader(self):
        root,job_id,count,fps,_ = self.key
        if not re.fullmatch(r"[a-zA-Z0-9_-]+",job_id):
            self._set_feedback("任務 ID 無效")
            return
        folder = Path(root)/"output"/"web_jobs"/job_id
        exe = Path(root)/"runtime"/"python.exe"
        if not (folder/"job.json").is_file() or not exe.is_file():
            self._set_feedback("找不到本機影片或解碼器，請確認 FlowHMR 資料夾")
            self.screen.show_image(None,self.feedback.text())
            return
        proc = self.process = C.QProcess(self)
        proc.readyReadStandardOutput.connect(lambda:self.read(proc))
        proc.started.connect(self.request)
        proc.finished.connect(lambda *_:self.failed(proc))
        proc.errorOccurred.connect(lambda *_:self.failed(proc))
        proc.start(str(exe),["-I","-B",str(Path(__file__).with_name("story_reader.py")),
                             str(folder),str(count),str(fps)])

    def failed(self,proc):
        if self.process is proc:
            self.stop_play()
            self.process = None
            proc.kill()
            self._set_feedback("無法讀取影片，請確認影片、幀率與追蹤範圍")
            self.feedback.setToolTip(bytes(proc.readAllStandardError()).decode(errors="replace")[-500:])
            proc.deleteLater()

    def read(self,proc):
        if proc is not self.process or not proc.canReadLine():
            return
        number,target,data = bytes(proc.readLine()).split()
        pix = G.QPixmap()
        if not pix.loadFromData(C.QByteArray.fromBase64(data)):
            self.failed(proc)
            return
        self.cache[int(number)] = int(target),pix
        if len(self.cache)>80:
            self.cache.popitem(last=False)
        self.busy = False
        self.paint_images()
        self.request()

    def is_video(self, frame):
        return type(frame) is int and self.key is not None and 0 <= frame < self.key[2]

    def request(self):
        if not self.sheet.isVisible() or self.busy or not self.process or self.process.state()!=C.QProcess.Running:
            return
        for f in ([self.frame] if self.right.isVisible() and self.seq else [])+[b.number for b in self.visible_tiles]:
            if self.is_video(f) and f not in self.cache:
                self.busy = True
                self.process.write(f"{f}\n".encode())
                return

    def expand(self):
        if not self.sheet.isHidden():
            self.leave_mode()
            return
        if not self.key:
            return
        self.setText("退出分鏡模式")
        C.QTimer.singleShot(1200, self.photos.preload)
        W.QApplication.instance().installEventFilter(self.photos)
        self.preview_card = self.editor.active
        self.right.show()
        self.sheet.show()
        self.modeChanged.emit(True)
        self._commit_history(True)
        self.render()
        if not self.process:
            self._set_feedback("")
            self.start_reader()

    def pick(self,index):
        if index == -1 and self.speed_mode.currentIndex() and self.seq:
            self.seek_preview(self.editor.timeline.bounds[0])
            return
        if 0 <= index < len(self.seq):
            self.preview_card = self.seq[index]
            self._set_position(self.preview_card.destination.value())
            self.hold.invalidate()
            self.render(follow_selection=False)

    def sync(self,card):
        self.queue_history()
        # Timeline edits refresh data without restarting the preview clock.
        if self.key:
            self.render()

    def render(self,*_,follow_selection=True):
        if not self.key or not self.sheet.isVisible():
            return
        self.playback_fps = timing.scene_fps()
        previous_index = self.slider.value()
        self.seq = sorted(self.editor.cards,key=lambda card:card.destination.value())
        count = len(self.seq)
        times = tuple(card.destination.value() for card in self.seq)
        timed = self.speed_mode.currentIndex()
        if timed and count:
            low, high = self.editor.timeline.bounds
            position = low if self._position is None else min(high, max(low, self._position))
            self._set_position(position)
            idx = bisect_right(times, position) - 1
            self.preview_card = self.seq[idx] if idx >= 0 else None
        else:
            if self.preview_card not in self.seq:
                self.preview_card = self.seq[min(previous_index,count-1)] if count else None
                self.hold.invalidate()
            idx = self.seq.index(self.preview_card) if count else -1
            if times != self._destinations or self._position is None:
                self.hold.invalidate()
                self._set_position(times[idx] if count else None)
        self._destinations = times
        self.frame = story_photos.source_key(self.preview_card) if idx >= 0 else None
        self.source_title.setText("自訂照片" if idx >= 0 and self.preview_card.photo else "動捕原片")
        if not count or (not timed and count<2):
            self.stop_play()
        for control in [self.slider,*self.transport]:
            control.setEnabled(count>1 or (timed and count==1))
        with C.QSignalBlocker(self.slider):
            self.slider.setRange(-1 if timed and count and low < times[0] else 0,max(0,count-1))
            self.slider.setValue(idx)
        self.card_counter.setText(f"{idx+1 if count else 0} / {count} 卡")
        self.empty.setVisible(not self.seq)
        self.scroll.setVisible(bool(self.seq))
        h = self.zoom.value()
        view = self.scroll.viewport()
        self.canvas.resize(view.width(),max(view.height(),len(self.seq)*h))
        bar = self.scroll.verticalScrollBar()
        bar.setSingleStep(max(1,h//3))
        if follow_selection and self.editor.active in self.seq:
            y = self.seq.index(self.editor.active)*h
            if y<bar.value() or y+h>bar.value()+view.height():
                bar.setValue(y-(view.height()-h)//2)
        self.populate()

    def jump(self,step):
        if self.seq:
            i = self.seq.index(self.preview_card) if self.preview_card in self.seq else -1
            self.pick(max(0,min(i+step,len(self.seq)-1)))

    def _reset_column(self, field):
        self.queue_history()
        for card in self.editor.cards:
            setattr(card, field, (1., 0., 0.))
        slider = self.image_sliders[field]
        if slider.value() == 100:
            self._refresh_image_sizes()
        else:
            slider.setValue(100)

    def _refresh_image_sizes(self, value=None):
        for row in self.visible_tiles:
            row.thumb.update()
            row.hmr.update()

    def populate(self,*_):
        if not self.key or not self.sheet.isVisible() or not hasattr(self,"seq"):
            return
        h = self.zoom.value()
        first = self.scroll.verticalScrollBar().value()//h
        count = self.scroll.viewport().height()//h+2
        frames = self.seq[first:first+count]
        while len(self.rows)<len(frames):
            self.rows.append(Row(self))
        self.visible_tiles = self.rows[:len(frames)]
        for i,row in enumerate(self.rows):
            if i>=len(frames):
                row.hide()
                continue
            row.setGeometry(0,(first+i)*h,self.canvas.width(),h-2)
            row.display(frames[i],first+i+1)
        self.paint_images()
        self.request()
        self.capture_timer.start(0 if self.right.isVisible() else 180)

    def close_renderer(self):
        proc,self.renderer = self.renderer,None
        self.pending = None
        self.render_error = ""
        if proc:
            proc.closeWriteChannel()
            proc.finished.connect(proc.deleteLater)
            C.QTimer.singleShot(5000,lambda: self.stop_orphan(proc))

    @staticmethod
    def stop_orphan(proc):
        try:
            if proc.state()!=C.QProcess.NotRunning:
                proc.kill()
        except RuntimeError:
            pass

    def open_effects(self):
        if self.effects_panel is None:
            self.effects_panel = story_effects.EffectsPanel(self.right,self.effects)
            self.effects_panel.changed.connect(self.change_effects)
        self.effects_panel.show()
        self.effects_panel.raise_()
        self.effects_panel.activateWindow()

    def change_effects(self,target,options):
        self.effects[target] = options
        self.profiles[target] = json.dumps(options,sort_keys=True)
        if self.render_error:
            self.render_error = ""
            self._set_feedback("")
        self.effect_timer.start(180)
        self.paint_images()

    def refresh_shots(self):
        self.close_renderer()
        self.shots.clear()
        self.paint_images()
        self.capture_timer.start(1)

    def capture_next(self):
        if not self.sheet.isVisible() or not self.key or self.pending is not None or self.render_error:
            return
        if self.effect_timer.isActive():
            return
        wanted = [(self.frame,self.profiles["preview"])] if self.right.isVisible() and self.seq else []
        wanted.extend((r.number,self.profiles["tiles"]) for r in self.visible_tiles)
        photos = {c.photo.key:c.photo for c in self.editor.cards if c.photo and c.photo.source}
        request = next((k for k in wanted if (self.is_video(k[0]) or k[0] in photos)
                        and k not in self.shots),None)
        if request is None:
            return
        if self.renderer is None:
            root,job,*_ = self.key
            if not re.fullmatch(r"[a-zA-Z0-9_-]+",job):
                return
            proc = self.renderer = C.QProcess(self)
            proc.readyReadStandardOutput.connect(lambda:self.read_pose(proc))
            proc.errorOccurred.connect(lambda *_:self.pose_failed(proc))
            proc.finished.connect(lambda *_:self.pose_failed(proc))
            proc.start(str(Path(root)/"runtime/python.exe"),
                       ["-I","-B",str(Path(__file__).with_name("story_render.py")),str(root),job])
        self.pending = request
        frame,profile = request
        payload = [frame, json.loads(profile)]
        if frame in photos:
            payload.append(photos[frame].pack())
        self.renderer.write((json.dumps(payload,allow_nan=False)+"\n").encode())

    def pose_failed(self,proc):
        if proc is not self.renderer:
            return
        detail = bytes(proc.readAllStandardError()).decode(errors="replace")[-600:]
        self.close_renderer()
        self.render_error = detail or "請確認 FlowHMR 已儲存 FBX 角色與動作資料。"
        self._set_feedback("無法預覽角色，請檢查 FlowHMR 的角色設定後按「更新角色」。")
        self.paint_images()

    def read_pose(self,proc):
        while proc is self.renderer and proc.canReadLine():
            parts = bytes(proc.readLine()).split()
            if len(parts)!=2 or not re.fullmatch(rb"p?[0-9]+", parts[0]):
                continue
            frame = int(parts[0]) if parts[0].isdigit() else parts[0].decode("ascii")
            pix = G.QPixmap()
            if not self.pending or frame != self.pending[0] or not pix.loadFromData(C.QByteArray.fromBase64(parts[1])):
                self.pose_failed(proc)
                return
            self.shots[self.pending] = pix
            self.pending = None
            if len(self.shots)>80:
                self.shots.popitem(last=False)
            self.paint_images()
            self.capture_next()

    def _paint_actor(self, view, frame, target):
        key = (frame,self.profiles[target])
        shot = self.shots.get(key)
        if shot is not None:
            self.shots.move_to_end(key)
            view.shot_key = key
            view.show_image(shot)
            return False
        # Keep the same pose visible across effect edits, never across frame changes.
        previous = getattr(view,"shot_key",None)
        if self.render_error or not previous or previous[0]!=frame or previous not in self.shots:
            view.show_image(None,"角色未載入" if self.render_error else "載入角色中…")
        return True

    def _pair(self, card, original, actor, profile):
        frame = story_photos.source_key(card)
        photo = card.photo
        actor.setToolTip(self.render_error or "")
        if photo:
            original.show_image(photo.image,photo.status)
            actor.setToolTip(photo.detail or self.render_error or photo.status)
            if not photo.source:
                progress = photo.progress if photo.status in ("準備中…", "計算中…") else None
                actor.show_image(None,photo.status,progress)
                return False
        elif not self.is_video(frame):
            original.show_image(None,"待指定" if frame == -1 else "超出範圍")
            actor.show_image(None,"等待來源")
            return False
        elif frame in self.cache:
            self.cache.move_to_end(frame)
            original.show_image(self.cache[frame][1])
        else:
            original.show_image(None,"載入中…" if self.process else self.feedback.text())
        return self._paint_actor(actor,frame,profile)

    def paint_images(self):
        if self.sheet.isHidden():
            return
        updating = False
        for row in self.visible_tiles:
            if row.card in self.editor.cards:
                updating |= self._pair(row.card,row.thumb,row.hmr,"tiles")
        if self.preview_card is None:
            self.screen.show_image(None)
            self.actor_view.show_image(None)
            if self.effects_panel:
                self.effects_panel.status.clear()
            return
        if self.right.isVisible():
            if self.preview_card in self.editor.cards:
                updating |= self._pair(self.preview_card,self.screen,self.actor_view,"preview")
        if self.effects_panel:
            self.effects_panel.status.setText("渲染失敗" if self.render_error else "更新預覽中…" if updating else "")
