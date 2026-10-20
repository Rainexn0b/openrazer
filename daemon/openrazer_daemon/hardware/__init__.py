# SPDX-License-Identifier: GPL-2.0-or-later

"""
Hardware collection
"""
import os
import inspect
from openrazer_daemon.hardware.device_base import RazerDevice

# Hack to get a list of hardware modules to import
HARDWARE_MODULES = sorted('openrazer_daemon.hardware.' + os.path.splitext(hw_file)[0] for hw_file in os.listdir(os.path.dirname(__file__)) if hw_file != 'device_base.py' and not hw_file.startswith('_') and hw_file.endswith('.py'))

# List of classes to exclude from the class finding
EXCLUDED_CLASSES = ('RazerDevice', 'RazerDeviceBrightnessSuspend')


def get_device_classes():
    """
    Get a list of hardware classes

    :return: List of RazerDevice subclasses
    :rtype: list of callable
    """
    classes = []
    seen = set()

    for hw_module in HARDWARE_MODULES:
        imported_module = __import__(hw_module, globals=globals(), locals=locals(), fromlist=['*'], level=0)

        for class_name, class_instance in imported_module.__dict__.items():
            if class_name in EXCLUDED_CLASSES or class_name.startswith('_') or not isinstance(class_instance, type):
                continue

            # Only concrete, locally defined physical device classes are USB
            # candidates. Imported helpers and future logical children must not
            # become extra profiles merely by appearing in a module namespace.
            if (class_instance.__module__ != hw_module or not issubclass(class_instance, RazerDevice)
                    or inspect.isabstract(class_instance) or class_instance.DEVICE_ROLE != 'physical'
                    or class_instance in seen):
                continue

            seen.add(class_instance)
            classes.append(class_instance)

    return sorted(classes, key=lambda cls: cls.__name__)
