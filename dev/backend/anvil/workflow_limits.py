"""Workflow 决策步骤的返工上限语义。

``max_rework`` 存的是允许自动打回的轮数。``UNLIMITED_REWORK``（-1）表示
不设上限：决策步骤可以一直打回并自动返工，直到人工主动调整或终止。
"""

UNLIMITED_REWORK = -1
