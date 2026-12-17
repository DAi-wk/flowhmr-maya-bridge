"""Storyboard preview options. These never enter the motion or bake settings."""
import json

try:
    from PySide6 import QtCore as C, QtWidgets as W, QtGui as G
except ImportError:
    from PySide2 import QtCore as C, QtWidgets as W, QtGui as G

OPTION = "flowhmrStoryEffectsV1"
TARGETS = {"tiles": "分鏡表預覽", "preview": "中央預覽"}
DEFAULTS = {"preview": "平衡", "tiles": "效能"}
BASE = dict(selfShadow=True, strength=65, softness=2, ground=True, opacity=45,
            blur=3, resolution=512, contact=True, spread=100, density=45,
            ao=False, aoStrength=65, radius=6, sun=True, angle=18, brightness=200,
            ambient=True, fill=125, tint="#ffffff", grid=True, lines=100, aa="一般")
PRESETS = {
    "效能": dict(BASE, selfShadow=False, ground=False),
    "平衡": BASE,
    "高品質": dict(BASE, resolution=1024, aa="高品質", ao=True),
}
# Toggle, label, parameter specifications (key, label, min, max, suffix).
GROUPS = [
    ("selfShadow", "角色自身陰影", [("strength","強度",0,100,"%"), ("softness","柔和度",1,6,"")]),
    ("ground", "地面投影", [("opacity","強度",0,100,"%"), ("blur","柔和度",1,8,"")]),
    ("contact", "腳底接觸陰影", [("spread","範圍",25,250,"%"), ("density","不透明度",0,100,"%")]),
    ("ao", "SSAO 環境遮蔽", [("aoStrength","強度",0,150,"%"), ("radius","半徑",1,20,"%")]),
    ("sun", "方向光", [("brightness","亮度",0,500,"%"), ("angle","方位角",-180,180,"°")]),
    ("ambient", "環境光", [("fill","亮度",0,400,"%")]),
    ("grid", "地面格線", [("lines","不透明度",0,100,"%")]),
]
CHOICES = {"resolution": (256,512,1024,2048), "aa": ("關閉","一般","高品質")}


def load_settings():
    from maya import cmds
    result = {key: PRESETS[name].copy() for key, name in DEFAULTS.items()}
    try:
        if not cmds.optionVar(exists=OPTION):
            return result
        data = json.loads(cmds.optionVar(q=OPTION))
    except (ValueError, TypeError, RuntimeError, AttributeError):
        return result
    limits = {k: (lo,hi) for _,_,fields in GROUPS for k,_,lo,hi,_ in fields}
    for key, options in result.items():
        saved = data.get(key) if isinstance(data,dict) else None
        if not isinstance(saved,dict):
            continue
        for k, default in options.items():
            value = saved.get(k)
            if type(value) is not type(default):
                continue
            if k in limits and not limits[k][0] <= value <= limits[k][1]:
                continue
            if k in CHOICES and value not in CHOICES[k]:
                continue
            if k == "tint" and not G.QColor(value).isValid():
                continue
            options[k] = value
    return result


class EffectsPanel(W.QDialog):
    changed = C.Signal(str, dict)

    def __init__(self, parent, settings):
        super().__init__(parent)
        self.setWindowTitle("渲染效果設定")
        self.setWindowFlags(self.windowFlags() & ~C.Qt.WindowContextHelpButtonHint)
        self.setStyleSheet("""
            QDialog {background:#202020;}
            QLabel,QCheckBox {color:#eeeeee; background:transparent;}
            QTabBar::tab {background:#303030; color:white; padding:5px 18px;}
            QTabBar::tab:selected {color:#ffe305; border-bottom:2px solid #ffe305;}
            QPushButton,QComboBox,QSpinBox {background:#353535; color:white;
                padding:3px; border:1px solid #565656; border-radius:3px;}
            QPushButton:hover {border-color:#ffe305;}
            QLabel:disabled,QCheckBox:disabled,QSpinBox:disabled,QComboBox:disabled {color:#888;}
        """)
        self.settings = {k:v.copy() for k,v in settings.items()}
        self._applied = {k:v.copy() for k,v in settings.items()}
        layout = W.QVBoxLayout(self)
        self.tabs = W.QTabBar()
        for title in TARGETS.values():
            self.tabs.addTab(title)
        layout.addWidget(self.tabs)
        self.fields, self.warnings, self.dependent = {}, {}, {}
        grid = W.QGridLayout()
        grid.setVerticalSpacing(9)
        layout.addLayout(grid)
        self.preset = W.QComboBox()
        self.preset.addItems([*PRESETS, "自訂"])
        grid.addWidget(W.QLabel("品質預設"),0,0)
        grid.addWidget(self.preset,0,1,1,2)
        for row,(key,label,specs) in enumerate(GROUPS,1):
            toggle = self.fields[key] = W.QCheckBox(label)
            toggle.toggled.connect(self.edit)
            grid.addWidget(toggle,row,0)
            self.dependent[key] = []
            for col,(k,title,lo,hi,suffix) in enumerate(specs):
                spin = self.fields[k] = W.QSpinBox()
                spin.setRange(lo,hi)
                spin.setSuffix(suffix)
                spin.setKeyboardTracking(False)
                spin.setAccessibleName(label + title)
                spin.valueChanged.connect(self.edit)
                caption = W.QLabel(title)
                grid.addWidget(caption,row,1+2*col)
                grid.addWidget(spin,row,2+2*col)
                self.dependent[key].extend([caption,spin])
            if key == "ambient":
                self.color = W.QPushButton("顏色")
                self.color.clicked.connect(self.choose_color)
                grid.addWidget(self.color,row,3,1,2)
                self.dependent[key].append(self.color)
            if key == "ao":
                self.add_warning(grid,row,key)
        for row,(key,items) in enumerate(CHOICES.items(),len(GROUPS)+1):
            combo = self.fields[key] = W.QComboBox()
            for item in items:
                combo.addItem(f"{item} px" if key=="resolution" else item,item)
            combo.currentIndexChanged.connect(self.edit)
            grid.addWidget(W.QLabel("陰影解析度" if key=="resolution" else "抗鋸齒"),row,0)
            grid.addWidget(combo,row,1,1,2)
            self.add_warning(grid,row,key)
        note = W.QLabel("自身陰影與地面投影需要方向光。調整會即時預覽，按「套用」或「確定」儲存兩頁設定。")
        note.setWordWrap(True)
        note.setStyleSheet("color:#bbb; font-size:11px;")
        layout.addWidget(note)
        buttons = W.QHBoxLayout()
        layout.addLayout(buttons)
        reset = W.QPushButton("恢復此頁預設")
        reset.setAutoDefault(False)
        reset.clicked.connect(lambda:self.apply_preset(DEFAULTS[self.target]))
        buttons.addWidget(reset)
        buttons.addStretch()
        self.status = W.QLabel()
        self.status.setStyleSheet("color:#ffe305;")
        buttons.addWidget(self.status)
        buttons.addStretch()
        for text, action in (("確定", self.accept), ("取消", self.reject), ("套用", self.apply_settings)):
            button = W.QPushButton(text)
            button.setMinimumWidth(64)
            button.setAutoDefault(False)
            button.setDefault(text == "確定")
            button.clicked.connect(action)
            buttons.addWidget(button)
        self.tabs.currentChanged.connect(self.populate)
        self.preset.currentTextChanged.connect(self.apply_preset)
        self.populate()

    def apply_settings(self):
        from maya import cmds
        cmds.optionVar(sv=(OPTION, json.dumps(self.settings)))
        self._applied = {k:v.copy() for k,v in self.settings.items()}

    def accept(self):
        self.apply_settings()
        super().accept()

    def reject(self):
        for key, options in self._applied.items():
            if self.settings[key] != options:
                self.settings[key] = options.copy()
                self.changed.emit(key, options.copy())
        self.populate()
        super().reject()

    @property
    def target(self):
        return tuple(TARGETS)[self.tabs.currentIndex()]

    def add_warning(self, grid, row, key):
        warning = self.warnings[key] = W.QLabel()
        warning.setMinimumWidth(145)
        grid.addWidget(warning,row,5)

    def warn(self,key,text="",detail="",severe=False):
        w = self.warnings[key]
        w.setStyleSheet("font-size:11px; color:" + ("#ff7777" if severe else "#ffae52"))
        w.setText("● " + text if text else "")
        w.setToolTip(detail)

    def sync(self):
        opts = self.settings[self.target]
        name = next((n for n,v in PRESETS.items() if v==opts),"自訂")
        with C.QSignalBlocker(self.preset):
            self.preset.setCurrentText(name)
        tint = opts["tint"]
        ink = "#111" if G.QColor(tint).lightness()>135 else "#fff"
        self.color.setStyleSheet(f"background:{tint};color:{ink};")
        for key,items in self.dependent.items():
            control = self.fields[key]
            control.setEnabled(opts["sun"] or key not in ("selfShadow","ground"))
            for item in items:
                item.setEnabled(control.isEnabled() and opts[key])
        shadow = opts["sun"] and (opts["selfShadow"] or opts["ground"])
        self.fields["resolution"].setEnabled(shadow)
        for key in self.warnings:
            self.warn(key)
        if opts["ao"]:
            self.warn("ao","GPU 負擔高","每個像素需額外取樣附近深度，可能拖慢預覽與縮圖生成。",True)
        if shadow and opts["resolution"]>=1024:
            high = opts["resolution"]==2048
            self.warn("resolution","GPU 負擔高" if high else "渲染速度可能降低",
                      "解析度加倍，陰影貼圖像素數增為四倍，增加 GPU 和顯示記憶體負擔。",high)
        if opts["aa"]=="高品質":
            self.warn("aa","渲染速度可能降低","以兩倍寬高渲染再縮小，需處理四倍像素。")

    def populate(self):
        for key,widget in self.fields.items():
            value = self.settings[self.target][key]
            with C.QSignalBlocker(widget):
                if key in CHOICES:
                    widget.setCurrentIndex(widget.findData(value))
                elif isinstance(widget,W.QCheckBox):
                    widget.setChecked(value)
                else:
                    widget.setValue(value)
        self.sync()

    def apply_preset(self,name):
        if name in PRESETS:
            self.settings[self.target] = PRESETS[name].copy()
            self.populate()
            self.commit()
        else:
            self.sync()

    def choose_color(self):
        opts = self.settings[self.target]
        color = W.QColorDialog.getColor(G.QColor(opts["tint"]),self,"環境光顏色")
        if color.isValid():
            opts["tint"] = color.name()
            self.commit()

    def edit(self):
        opts = self.settings[self.target]
        for key,widget in self.fields.items():
            if key in CHOICES:
                opts[key] = widget.currentData()
            elif isinstance(widget,W.QCheckBox):
                opts[key] = widget.isChecked()
            else:
                opts[key] = widget.value()
        self.commit()

    def commit(self):
        self.sync()
        self.changed.emit(self.target,self.settings[self.target].copy())
