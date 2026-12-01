# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Registry for optional benchmark gates run after fixture confirmation."""

import official_popcnt

# Each adapter owns its supported packet names, case inventory and measurement.
GATES = {'official_popcnt': official_popcnt}
LEGACY_GATE_FLAGS = {'official_popcnt'}
LEGACY_KEYS = frozenset(LEGACY_GATE_FLAGS | official_popcnt.LEGACY_PROFILE_KEYS)


def selected(policy):
    """Return the report key and adapter, preserving archived policy keys."""
    name = policy.get('benchmark_gate')
    if 'benchmark_gate' in policy:
        if not isinstance(name, str) or name not in GATES:
            raise ValueError('unknown benchmark_gate')
        if LEGACY_KEYS & policy.keys():
            raise ValueError('use benchmark_gate or the legacy gate flag, not both')
    else:
        for key in LEGACY_GATE_FLAGS & policy.keys():
            if type(policy[key]) is not bool:
                raise ValueError(f'{key} must be a boolean')
            if policy[key]:
                name = key
    official_popcnt.validate_profile(policy)
    if name is None:
        return None
    if policy.get('protocol') != 'paired':
        raise ValueError(f'{name} requires paired T1 when enabled')
    return name, GATES[name]


def validate_packet(gate, manifest, policy):
    official_popcnt.validate_profile(policy, manifest)
    if gate is None:
        return
    name, adapter = gate
    if manifest['name'] != adapter.PACKETS.get((manifest['target'], policy['type'])):
        raise ValueError(f'{name} requires a matching reviewed fixture packet')


def regression_only_cases(policy, cases):
    return official_popcnt.regression_only_cases(policy, cases)


def oracle_flags(manifest):
    return official_popcnt.oracle_flags(manifest)


def source_files():
    return tuple(sorted({__name__ + '.py', *(adapter.__name__ + '.py' for adapter in GATES.values())}))
