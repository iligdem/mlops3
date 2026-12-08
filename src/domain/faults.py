"""Deterministic, controllable fault injection for the domain service.

Modes are consumed at most once per process and are meant for tests only:
  none | lost_write_response_once | error_500_once | error_429_once | timeout_once
"""

import asyncio
import os
from dataclasses import dataclass


@dataclass
class FaultState:
    mode: str = "none"

    def take(self) -> str:
        mode = self.mode
        if mode != "none":
            self.mode = "none"
        return mode


def initial_fault_state() -> FaultState:
    return FaultState(mode=os.environ.get("DOMAIN_FAULT_MODE", "none"))


async def apply_timeout() -> None:
    await asyncio.sleep(65)
