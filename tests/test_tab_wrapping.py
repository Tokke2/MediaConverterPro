"""Regressions for QTabWidget ownership during scroll-container setup.

The fake reproduces Qt's automatic tab removal when a page is reparented,
so this can run without a native Qt installation.
"""
import ast
import os
import unittest
from pathlib import Path
from types import SimpleNamespace

source = Path(__file__).resolve().parents[1] / 'fotoverktyg.pyw'
tree = ast.parse(source.read_text(encoding='utf-8'))
window_class = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Window')
wrap = next(n for n in window_class.body if isinstance(n, ast.FunctionDef) and n.name == 'wrap_tab_contents')

class Widget:
    def __init__(self, **props):
        self.props = props
        self.owner = None
        self.maximum_width = None
    def property(self, name):
        return self.props.get(name)
    def setProperty(self, name, value):
        self.props[name] = value
    def setMaximumWidth(self, width):
        self.maximum_width = width

class Tabs:
    def __init__(self, pages):
        self.pages = [(p, title) for p, title in pages]
        for page, _ in self.pages:
            page.owner = self
    def count(self): return len(self.pages)
    def widget(self, index): return self.pages[index][0] if index < len(self.pages) else None
    def tabText(self, index): return self.pages[index][1]
    def removeTab(self, index):
        page, _ = self.pages.pop(index)
        page.owner = None
    def insertTab(self, index, widget, title):
        self.pages.insert(index, (widget, title))
        widget.owner = self

class Layout:
    def __init__(self, parent): self.parent = parent
    def setContentsMargins(self, *args): pass
    def addStretch(self, *args): pass
    def addWidget(self, widget):
        # QTabWidget removes pages automatically when they are reparented.
        if widget.owner is not None:
            owner = widget.owner
            owner.removeTab(next(i for i, (page, _) in enumerate(owner.pages) if page is widget))

class Scroll(Widget):
    def setWidgetResizable(self, value): pass
    def setHorizontalScrollBarPolicy(self, policy): pass
    def setVerticalScrollBarPolicy(self, policy): pass
    def setFrameShape(self, shape): pass
    def setWidget(self, widget): self.content = widget

qtwidgets = SimpleNamespace(QScrollArea=Scroll, QWidget=Widget, QHBoxLayout=Layout,
                            QFrame=SimpleNamespace(Shape=SimpleNamespace(NoFrame=0)))
qtcore = SimpleNamespace(Qt=SimpleNamespace(ScrollBarPolicy=SimpleNamespace(ScrollBarAsNeeded=0)))
namespace = {'QtWidgets': qtwidgets, 'QtCore': qtcore}
exec(compile(ast.Module(body=[wrap], type_ignores=[]), str(source), 'exec'), namespace)

class TabWrappingTests(unittest.TestCase):
    def test_every_page_remains_available_and_in_order(self):
        originals = [Widget(mediaMode='photo' if i % 2 == 0 else 'both', wideContent=(i == 1))
                     for i in range(17)]
        titles = ['tab-' + str(i) for i in range(len(originals))]
        tabs = Tabs(list(zip(originals, titles)))
        window = SimpleNamespace(tabs=tabs)
        namespace['wrap_tab_contents'](window)
        self.assertEqual(tabs.count(), len(originals))
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())], titles)
        for index, page in enumerate(originals):
            wrapper = tabs.widget(index)
            self.assertIs(wrapper, window.tab_wrappers[page])
            self.assertEqual(wrapper.property('tabVisibilityKey'), titles[index])
            self.assertEqual(wrapper.property('mediaMode'), page.property('mediaMode'))
            self.assertEqual(page.maximum_width, 1760 if index == 1 else 1080)

class NativeQtTabWrappingTests(unittest.TestCase):
    def test_real_tab_widget_keeps_all_pages(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        try:
            from PyQt6 import QtCore, QtWidgets
        except ImportError as exc:
            self.skipTest(f'Qt is not available: {exc}')
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        tabs = QtWidgets.QTabWidget()
        pages = [QtWidgets.QWidget() for _ in range(17)]
        for index, page in enumerate(pages):
            page.setProperty('mediaMode', 'photo')
            tabs.addTab(page, 'tab-' + str(index))
        env = {'QtWidgets': QtWidgets, 'QtCore': QtCore}
        exec(compile(ast.Module(body=[wrap], type_ignores=[]), str(source), 'exec'), env)
        window = SimpleNamespace(tabs=tabs)
        env['wrap_tab_contents'](window)
        self.assertEqual(tabs.count(), len(pages))
        for index, page in enumerate(pages):
            self.assertIs(tabs.widget(index), window.tab_wrappers[page])
            self.assertEqual(tabs.tabText(index), 'tab-' + str(index))
            tabs.setCurrentWidget(window.tab_wrappers[page])
            self.assertIs(tabs.currentWidget(), window.tab_wrappers[page])
        tabs.close()
        self.assertIsNotNone(app)

if __name__ == '__main__':
    unittest.main()
