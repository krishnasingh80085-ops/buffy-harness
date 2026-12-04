"""Real adapters for the 63 integrated repositories.

Each class is registered in `harness/registry.yaml`. Adapters never raise into the UI:
the base class converts failures into structured `AdapterResult`s.
"""
