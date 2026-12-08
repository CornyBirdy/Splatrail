"""Splatrail Prep: a LichtFeld Studio plugin that gets a dataset ready for training."""
import lichtfeld as lf

from .panels.main_panel import MainPanel

_classes = [MainPanel]


def on_load():
    for cls in _classes:
        lf.register_class(cls)
    lf.log.info("splatrail_prep loaded")


def on_unload():
    for cls in reversed(_classes):
        lf.unregister_class(cls)
    lf.log.info("splatrail_prep unloaded")
