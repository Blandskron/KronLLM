from django.contrib.auth.hashers import ScryptPasswordHasher


class FastScrypt(ScryptPasswordHasher):
    """El mismo algoritmo, sin el coste que lo hace seguro. Solo para no esperar en las pruebas."""

    work_factor = 2
    parallelism = 1
