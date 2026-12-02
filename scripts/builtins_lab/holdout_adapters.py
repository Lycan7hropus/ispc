# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Reviewed finalist holdout adapters selected by campaign configuration."""

from importlib import import_module

ADAPTERS = {'popcnt': 'popcnt_holdout'}


def get(name):
    if name not in ADAPTERS:
        raise ValueError(f'unknown holdout adapter: {name}')
    return import_module(ADAPTERS[name])
