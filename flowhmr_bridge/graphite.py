"""Shared matte finish for upper-panel surfaces."""
try:
    from PySide6 import QtCore, QtGui
except ImportError:
    from PySide2 import QtCore, QtGui


def paint_graphite(painter, rect):
    painter.save()
    area = QtCore.QRectF(rect).adjusted(1, 1, -1, -1)
    clip = QtGui.QPainterPath()
    clip.addRoundedRect(area, 4, 4)
    painter.setClipPath(clip, QtCore.Qt.IntersectClip)
    fill = QtGui.QLinearGradient(area.topLeft(), area.bottomRight())
    fill.setColorAt(0, QtGui.QColor("#191919"))
    fill.setColorAt(.58, QtGui.QColor("#242424"))
    fill.setColorAt(1, QtGui.QColor("#454545"))
    painter.fillRect(area, fill)
    for style, alpha in ((QtCore.Qt.BDiagPattern, 14), (QtCore.Qt.Dense7Pattern, 12)):
        painter.fillRect(area, QtGui.QBrush(QtGui.QColor(255, 255, 255, alpha), style))
    painter.restore()
