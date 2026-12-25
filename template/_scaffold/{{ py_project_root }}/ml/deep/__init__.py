"""Optional deep-learning capability: a torch MLP that plugs into the model registry.

Rendered only under the `include_deep_learning` copier flag. Nothing here is imported
by `import ml`; the registry reaches `ml.deep.torch_mlp` lazily and treats its absence
as a skip (see `ml.selection.registry._optional_import`).
"""
