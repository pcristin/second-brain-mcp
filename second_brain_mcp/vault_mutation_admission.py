"""Compatibility entry point for the explicit mutation coordinator."""


def mutation_admission_lock(vault):
    return vault.mutations.mutation()
