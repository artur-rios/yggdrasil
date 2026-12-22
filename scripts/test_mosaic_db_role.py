"""Tests for mosaic-api's database init script (stacks/mosaic-api.proxy.yml, the `mosaic-db-init` config): on a new
volume, PostgreSQL's image runs it once, and it creates the role and the database MOSAIC_DATA_CONNECTIONSTRING names.
It is moneta-api's script with mosaic's names, so test_moneta_db_role's tests run on it unchanged, and one more
test pins that it stays so.

The container tests run the shipped config through Docker Compose, in a project of their own with only the database:
    YGG_DOCKER_TESTS=1 python3 -m unittest test_mosaic_db_role
"""

import unittest

import test_moneta_db_role as moneta


class MosaicShipped(moneta.Shipped):
    NAME = "mosaic"
    STACK = moneta.REPOSITORY / "stacks" / "mosaic-api.proxy.yml"
    VARIABLE = "MOSAIC_DATA_CONNECTIONSTRING"
    CONFIG = "mosaic-db-init"
    TARGET = "/docker-entrypoint-initdb.d/10-mosaic-role.sh"


class StackTests(MosaicShipped, moneta.StackTests):
    def test_given_both_init_scripts_when_compared_then_mosaics_is_monetas_with_its_names(self):
        monetas = moneta.Shipped().stack()["configs"]["moneta-db-init"]["content"]
        mosaics = self.stack()["configs"][self.CONFIG]["content"]
        self.assertEqual(mosaics, monetas.replace("moneta", "mosaic").replace("MONETA", "MOSAIC"))


class InitScriptTests(MosaicShipped, moneta.InitScriptTests):
    pass


if __name__ == "__main__":
    unittest.main()
