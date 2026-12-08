from __future__ import annotations

from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import IntegrityError, models, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from stable.release_0078_test_fixture import use_historical_migration_contract
from stable.test_migration_database_helpers import isolated_migration_database
from django.db.migrations.executor import MigrationExecutor
from django.db import connection

from stable.models import (
    HistoricalRaceEventTarget,
    RaceEvent,
    RaceEventAlias,
    RaceEventPublicPath,
    RaceEventProductCanonicalLink,
    RaceSeries,
)
from stable.services.historical_race_calendar_admission import (
    enter_historical_calendar_maintenance,
)


def _event_payload(*, year: int, slug: str, series: RaceSeries) -> dict:
    return {
        "year": year,
        "edition_year": year,
        "slug": slug,
        "series_key": series.key,
        "original_name": slug,
        "chinese_name": slug,
        "country_region": series.country_region,
        "racecourse": "Sha Tin",
        "grade_text": "G1",
        "surface": "turf",
        "local_date": date(year, 1, 1),
        "race_series": series,
    }


class ReleaseBSchemaStateTests(SimpleTestCase):
    def test_event_identity_uses_non_null_series_and_edition(self):
        constraints = {constraint.name: constraint for constraint in RaceEvent._meta.constraints}
        self.assertNotIn("uq_race_event_series_year", constraints)
        constraint = constraints["uq_race_event_series_edition"]
        self.assertEqual(constraint.fields, ("race_series", "edition_year"))
        self.assertEqual(
            constraint.condition,
            models.Q(race_series__isnull=False, edition_year__isnull=False),
        )

    def test_target_identity_only_constrains_non_superseded_rows(self):
        constraints = {
            constraint.name: constraint
            for constraint in HistoricalRaceEventTarget._meta.constraints
        }
        self.assertNotIn("uq_historical_target_series_year", constraints)
        constraint = constraints["uq_hist_target_active_series_year"]
        self.assertEqual(constraint.fields, ("race_series", "year"))
        self.assertEqual(
            constraint.condition,
            ~models.Q(resolution_status="superseded"),
        )


class ReleaseBSchemaPreflightTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        use_historical_migration_contract(self, isolate_django_migrations=True)
        self.enterContext(isolated_migration_database())
        MigrationExecutor(connection).migrate([("stable", "0078_externalhorse_profile_snapshot")])
        self.series = RaceSeries.objects.create(
            key="release-b-preflight",
            country_region="hong_kong",
            canonical_name_original="Release B Preflight",
            chinese_name="Release B 预检",
        )

    def test_forward_reports_duplicate_series_edition_without_writing(self):
        from stable.services.historical_calendar_release_b_schema import (
            check_release_b_schema_compatibility,
        )

        before = RaceEvent._base_manager.count()
        with patch(
            "stable.services.historical_calendar_release_b_schema._event_conflicts",
            return_value=[
                {
                    "race_series_id": self.series.pk,
                    "edition_year": 2025,
                    "event_ids": [101, 102],
                }
            ],
        ):
            result = check_release_b_schema_compatibility(
                direction="forward", allow_nonproduction_database=True
            )
        after = RaceEvent._base_manager.count()

        self.assertFalse(result["ok"])
        self.assertEqual(result["event_conflict_count"], 1)
        self.assertEqual(result["target_conflict_count"], 0)
        self.assertRegex(result["rows_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(after, before)

    def test_management_command_emits_machine_readable_identity(self):
        from io import StringIO
        import json

        output = StringIO()
        with patch(
            "stable.services.historical_calendar_release_b_schema.database_vendor_contract",
            return_value={"ok": True, "expected": "postgresql", "actual": "postgresql"},
        ), patch(
            "stable.services.historical_calendar_release_b_schema._postgres_catalog_state",
            return_value={"ok": True, "drift_paths": [], "catalog_sha256": "c" * 64},
        ):
            call_command(
                "check_historical_calendar_release_b_schema",
                direction="forward",
                json_output=True,
                stdout=output,
            )
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["schema_version"], "migration-history-repair-preflight/v3")
        self.assertEqual(payload["direction"], "forward")
        self.assertIn("migration_leaf", payload)
        self.assertIn("database_identity_sha256", payload)
        self.assertRegex(payload["rows_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(
            payload["migration_leaf"],
            "stable.0078_externalhorse_profile_snapshot",
        )

    def test_unknown_applied_stable_migration_fails_closed(self):
        from stable.services.historical_calendar_release_b_schema import (
            check_release_b_schema_compatibility,
        )

        with patch(
            "stable.services.historical_calendar_release_b_schema."
            "MigrationRecorder.applied_migrations",
            return_value={
                ("stable", "0071_historical_calendar_release_b"),
                ("stable", "9999_unknown_production_migration"),
            },
        ), patch(
            "stable.services.historical_calendar_release_b_schema."
            "MigrationLoader.check_consistent_history"
        ):
            result = check_release_b_schema_compatibility(
                direction="forward", allow_nonproduction_database=True
            )

        self.assertFalse(result["ok"])
        self.assertFalse(result["migration_graph_known"])
        self.assertEqual(
            result["unknown_applied_migrations"],
            ["stable.9999_unknown_production_migration"],
        )

    def test_preflight_command_rejects_unknown_applied_stable_migration(self):
        import json
        from io import StringIO

        from django.core.management.base import CommandError

        output = StringIO()
        with patch(
            "stable.services.historical_calendar_release_b_schema."
            "MigrationRecorder.applied_migrations",
            return_value={
                ("stable", "0071_historical_calendar_release_b"),
                ("stable", "9999_unknown_production_migration"),
            },
        ), patch(
            "stable.services.historical_calendar_release_b_schema.database_vendor_contract",
            return_value={"ok": True, "expected": "postgresql", "actual": "postgresql"},
        ), patch(
            "stable.services.historical_calendar_release_b_schema."
            "MigrationLoader.check_consistent_history"
        ), patch(
            "stable.services.historical_calendar_release_b_schema._postgres_catalog_state",
            return_value={"ok": True, "drift_paths": [], "catalog_sha256": "c" * 64},
        ), self.assertRaisesMessage(CommandError, "schema preflight failed"):
            call_command(
                "check_historical_calendar_release_b_schema",
                direction="forward",
                json_output=True,
                expected_migration_leaf=(
                    "stable.0071_historical_calendar_release_b"
                ),
                stdout=output,
            )

        payload = json.loads(output.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(
            payload["unknown_applied_migrations"],
            ["stable.9999_unknown_production_migration"],
        )

    def test_superseded_target_requires_same_series_year_active_survivor(self):
        survivor = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2024,
            country_region="hong_kong",
        )
        duplicate = HistoricalRaceEventTarget(
            race_series=self.series,
            year=2025,
            country_region="hong_kong",
            resolution_status="superseded",
            superseded_by=survivor,
            superseded_at=timezone.now(),
            supersession_manifest_sha256="a" * 64,
        )
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            duplicate.full_clean()

    def test_target_with_existing_dependents_cannot_be_superseded_again(self):
        from django.core.exceptions import ValidationError

        middle = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2024,
            country_region="hong_kong",
        )
        HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2024,
            country_region="hong_kong",
            resolution_status="superseded",
            superseded_by=middle,
            superseded_at=timezone.now(),
            supersession_manifest_sha256="a" * 64,
        )
        final = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2025,
            country_region="hong_kong",
        )
        middle.year = 2025
        middle.resolution_status = "superseded"
        middle.superseded_by = final
        middle.superseded_at = timezone.now()
        middle.supersession_manifest_sha256 = "b" * 64

        with self.assertRaisesMessage(ValidationError, "禁止形成多层替代链"):
            middle.full_clean()

    def test_b_only_event_shape_passes_forward_and_blocks_reverse_preflight(self):
        # 此测试固定在 0078 schema；必须使用该代模型，不能写入后续新增字段。
        historical = MigrationExecutor(connection).loader.project_state(
            [("stable", "0078_externalhorse_profile_snapshot")]
        ).apps
        HistoricalEvent = historical.get_model("stable", "RaceEvent")
        series = historical.get_model("stable", "RaceSeries").objects.get(pk=self.series.pk)
        HistoricalEvent._base_manager.bulk_create(
            [
                HistoricalEvent(
                    **{
                        **_event_payload(
                            year=2024,
                            slug="release-b-public-year-a",
                            series=series,
                        ),
                        "edition_year": 2024,
                    }
                ),
                HistoricalEvent(
                    **{
                        **_event_payload(
                            year=2024,
                            slug="release-b-public-year-b",
                            series=series,
                        ),
                        "edition_year": 2025,
                    }
                ),
            ]
        )
        from stable.services.historical_calendar_release_b_schema import (
            check_release_b_schema_compatibility,
        )

        self.assertTrue(check_release_b_schema_compatibility(
            direction="forward", allow_nonproduction_database=True
        )["ok"])
        self.assertFalse(check_release_b_schema_compatibility(
            direction="reverse", allow_nonproduction_database=True
        )["ok"])

    def test_active_target_unique_allows_superseded_audit_row(self):
        HistoricalRaceEventTarget._base_manager.bulk_create(
            [
                HistoricalRaceEventTarget(
                    race_series=self.series,
                    year=2024,
                    country_region="hong_kong",
                ),
                HistoricalRaceEventTarget(
                    race_series=self.series,
                    year=2024,
                    country_region="hong_kong",
                    resolution_status="superseded",
                ),
            ]
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            HistoricalRaceEventTarget._base_manager.bulk_create(
                [
                    HistoricalRaceEventTarget(
                        race_series=self.series,
                        year=2024,
                        country_region="hong_kong",
                    )
                ]
            )


class ReleaseBDeployContractTests(SimpleTestCase):
    def test_deploy_runs_candidate_preflight_before_release_orchestration(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        for relative in ("deploy/deploy.sh", "deploy/deploy_lowcost.sh"):
            script = (root / relative).read_text(encoding="utf-8")
            build = script.index('build web')
            preflight = script.index('run_historical_calendar_release_b_preflight.sh')
            release = script.index('run_application_release.sh')
            self.assertLess(build, preflight, relative)
            self.assertLess(preflight, release, relative)
        wrapper = (root / "deploy/run_historical_calendar_release_b_preflight.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("run --rm --no-deps", wrapper)
        self.assertIn("create_historical_calendar_release_b_handoff", wrapper)
        self.assertIn("EXPECTED_CANDIDATE_COMMIT", wrapper)
        self.assertIn("EXPECTED_CANDIDATE_IMAGE_ID", wrapper)
        self.assertIn("EXPECTED_PRODUCTION_DB_IDENTITY_SHA256", wrapper)
        self.assertIn("RELEASE_B_PREFLIGHT_ARTIFACT_PATH", wrapper)
        self.assertIn("deployment-lock-token-sha256", wrapper)


class ReleaseB0077ReleaseContractTests(SimpleTestCase):
    M0075 = "stable.0075_race_data_source_priority_and_reported_position"
    M0076 = "stable.0076_alter_externaldataimporterror_racing_region_and_more"
    M0077 = "stable.0077_racing_api_horse_identity_staging"
    M0078 = "stable.0078_externalhorse_profile_snapshot"

    def test_forward_plan_has_exact_0075_0076_0077_boundaries(self):
        from stable.services.historical_calendar_release_b_schema import (
            LEGACY_0077_FORWARD_STATES as ALLOWED_FORWARD_STATES,
            LEGACY_0077_TARGET as TARGET,
        )

        self.assertEqual(TARGET, ("stable", self.M0077.removeprefix("stable.")))
        self.assertEqual(
            ALLOWED_FORWARD_STATES[(self.M0075,)],
            [
                self.M0076.removeprefix("stable."),
                self.M0077.removeprefix("stable."),
            ],
        )
        self.assertEqual(
            ALLOWED_FORWARD_STATES[(self.M0076,)],
            [self.M0077.removeprefix("stable.")],
        )
        self.assertEqual(ALLOWED_FORWARD_STATES[(self.M0077,)], [])

    def test_0076_legacy_state_cannot_enter_current_manual_release(self):
        from stable.services.historical_calendar_release_b_handoff import (
            authorize_handoff_action,
        )

        self.assertFalse(
            authorize_handoff_action(
                leaf_set=[self.M0076],
                action="manual-release",
                restricted_marker_ok=False,
            )["ok"]
        )
        self.assertFalse(
            authorize_handoff_action(
                leaf_set=[self.M0076],
                action="deploy",
                restricted_marker_ok=False,
            )["ok"]
        )
        self.assertFalse(
            authorize_handoff_action(
                leaf_set=[self.M0076],
                action="forward-resume",
                restricted_marker_ok=True,
            )["ok"]
        )
        self.assertFalse(
            authorize_handoff_action(
                leaf_set=[self.M0076],
                action="rollback",
                restricted_marker_ok=False,
            )["ok"]
        )
        self.assertFalse(
            authorize_handoff_action(
                leaf_set=[self.M0075],
                action="rollback",
                restricted_marker_ok=False,
            )["ok"]
        )
        self.assertFalse(
            authorize_handoff_action(
                leaf_set=[self.M0077],
                action="rollback",
                restricted_marker_ok=False,
            )["ok"]
        )

    def test_candidate_graph_with_0078_or_later_fails_closed(self):
        from types import SimpleNamespace

        from stable.services.historical_calendar_release_b_schema import (
            _migration_state,
        )

        target = ("stable", self.M0077.removeprefix("stable."))
        later = ("stable", "0078_unreviewed_follow_on")
        graph = SimpleNamespace(
            node_map={
                target: SimpleNamespace(children={later}),
                later: SimpleNamespace(children=set()),
            },
            forwards_plan=lambda node: [node],
        )
        loader = SimpleNamespace(
            graph=graph,
            check_consistent_history=lambda connection: None,
        )
        with patch(
            "stable.services.historical_calendar_release_b_schema.MigrationLoader",
            return_value=loader,
        ), patch(
            "stable.services.historical_calendar_release_b_schema."
            "MigrationRecorder.applied_migrations",
            return_value={target},
        ):
            state = _migration_state()
        self.assertEqual(
            state["candidate_post_target_migrations"],
            ["stable.0078_unreviewed_follow_on"],
        )
        self.assertFalse(state["migration_graph_target_exclusive"])
        self.assertFalse(state["migration_state_allowed"])

    @staticmethod
    def _catalog_fixture() -> dict:
        from stable.services.historical_calendar_release_b_schema import (
            RACING_API_STAGING_EXTERNAL_HORSE_COLUMNS,
            RACING_API_STAGING_INDEX_CONTRACT,
            RACING_API_STAGING_TABLE_COLUMNS,
        )

        columns = []
        for name, (field_type, not_null) in (
            RACING_API_STAGING_EXTERNAL_HORSE_COLUMNS.items()
        ):
            columns.append(
                {
                    "table_name": "stable_externalhorse",
                    "column_name": name,
                    "type": field_type,
                    "not_null": not_null,
                    "identity": "",
                    "default_expr": "",
                }
            )
        for table, fields in RACING_API_STAGING_TABLE_COLUMNS.items():
            for name, (field_type, not_null, identity) in fields.items():
                columns.append(
                    {
                        "table_name": table,
                        "column_name": name,
                        "type": field_type,
                        "not_null": not_null,
                        "identity": identity,
                        "default_expr": "",
                    }
                )

        def constraint(
            table: str,
            name: str,
            kind: str,
            columns: list[str],
            *,
            definition: str = "",
            target: str = "",
        ) -> dict:
            foreign = kind == "f"
            return {
                "table_name": table,
                "name": name,
                "type": kind,
                "validated": True,
                "deferrable": foreign,
                "initially_deferred": foreign,
                "definition": definition,
                "target_schema": "public" if foreign else "",
                "target_table": target,
                "columns": columns,
                "target_columns": ["id"] if foreign else [],
                "update_action": "a" if foreign else " ",
                "delete_action": "a" if foreign else " ",
                "match_type": "s" if foreign else " ",
            }

        identity = "stable_horseexternalidentity"
        variant = "stable_horsenamevariant"
        constraints = [
            constraint(
                identity,
                "horse_ext_payload_sha_valid",
                "c",
                ["payload_sha256"],
                definition=(
                    "CHECK ((((payload_sha256)::text = ''::text) OR "
                    "((payload_sha256)::text ~ '^[0-9a-f]{64}$'::text)))"
                ),
            ),
            constraint(
                identity,
                "horse_ext_verified_evidence",
                "c",
                [
                    "status",
                    "evidence_url",
                    "payload_sha256",
                    "verified_at",
                    "verified_by_id",
                ],
                definition=(
                    "CHECK (((NOT ((status)::text = 'verified'::text)) OR "
                    "((NOT ((evidence_url)::text = ''::text)) AND "
                    "(NOT ((payload_sha256)::text = ''::text)) AND "
                    "(verified_at IS NOT NULL) AND (verified_by_id IS NOT NULL))))"
                ),
            ),
            constraint(
                identity,
                "stable_horseexternal_horse_profile_id_843b6204_fk_stable_ho",
                "f",
                ["horse_profile_id"],
                target="stable_horseprofile",
            ),
            constraint(
                identity,
                "stable_horseexternal_verified_by_id_479b81b3_fk_auth_user",
                "f",
                ["verified_by_id"],
                target="auth_user",
            ),
            constraint(identity, "stable_horseexternalidentity_pkey", "p", ["id"]),
            constraint(
                identity,
                "uq_horse_ext_identity_source_ns_id",
                "u",
                ["source", "namespace", "external_id"],
            ),
            constraint(
                variant,
                "horse_name_payload_sha_valid",
                "c",
                ["payload_sha256"],
                definition=(
                    "CHECK ((((payload_sha256)::text = ''::text) OR "
                    "((payload_sha256)::text ~ '^[0-9a-f]{64}$'::text)))"
                ),
            ),
            constraint(
                variant,
                "horse_name_variant_exactly_one_entity",
                "c",
                ["horse_profile_id", "external_horse_id"],
                definition=(
                    "CHECK ((((horse_profile_id IS NOT NULL) AND "
                    "(external_horse_id IS NULL)) OR ((horse_profile_id IS NULL) "
                    "AND (external_horse_id IS NOT NULL))))"
                ),
            ),
            constraint(
                variant,
                "horse_name_variant_valid_range",
                "c",
                ["valid_from", "valid_to"],
                definition=(
                    "CHECK (((valid_from IS NULL) OR (valid_to IS NULL) OR "
                    "(valid_from <= valid_to)))"
                ),
            ),
            constraint(
                variant,
                "stable_horsenamevari_external_horse_id_9b027f60_fk_stable_ex",
                "f",
                ["external_horse_id"],
                target="stable_externalhorse",
            ),
            constraint(
                variant,
                "stable_horsenamevari_horse_profile_id_cc509a6e_fk_stable_ho",
                "f",
                ["horse_profile_id"],
                target="stable_horseprofile",
            ),
            constraint(variant, "stable_horsenamevariant_pkey", "p", ["id"]),
        ]
        indexes = []
        for name, (
            table,
            unique,
            index_columns,
            operator_classes,
            predicate,
        ) in RACING_API_STAGING_INDEX_CONTRACT.items():
            indexes.append(
                {
                    "table_name": table,
                    "name": name,
                    "method": "btree",
                    "unique": unique,
                    "valid": True,
                    "ready": True,
                    "live": True,
                    "columns": index_columns,
                    "operator_classes": operator_classes,
                    "predicate": predicate,
                }
            )
        sequences = [
            {
                "name": f"{table}_id_seq",
                "owned_table": table,
                "owned_column": "id",
                "dependency_type": "i",
                "type": "bigint",
                "start": 1,
                "increment": 1,
                "min": 1,
                "max": 9223372036854775807,
                "cache": 1,
                "cycle": False,
            }
            for table in RACING_API_STAGING_TABLE_COLUMNS
        ]
        relations = [
            {"name": "stable_horseexternalidentity", "kind": "r"},
            {"name": "stable_horsenamevariant", "kind": "r"},
            {"name": "stable_horseexternalidentity_id_seq", "kind": "S"},
            {"name": "stable_horsenamevariant_id_seq", "kind": "S"},
            *[
                {"name": name, "kind": "i"}
                for name in RACING_API_STAGING_INDEX_CONTRACT
            ],
        ]
        return {
            "schema_name": "public",
            "columns": columns,
            "constraints": constraints,
            "indexes": indexes,
            "sequences": sequences,
            "relations": relations,
        }

    def test_pure_0077_catalog_validator_covers_columns_fks_checks_and_indexes(self):
        import copy

        from stable.services.historical_calendar_release_b_schema import (
            validate_racing_api_horse_staging_catalog_contract,
        )

        valid = self._catalog_fixture()
        self.assertEqual(
            validate_racing_api_horse_staging_catalog_contract(
                contract=valid, migration_applied=True
            ),
            [],
        )
        mutations = (
            (
                "column",
                lambda payload: payload["columns"].pop(0),
                "0077.externalhorse_columns",
            ),
            (
                "fk",
                lambda payload: payload["constraints"][2].update(
                    target_table="wrong_table"
                ),
                "0077.foreign_key:horse_profile_id:stable_horseprofile",
            ),
            (
                "fk-schema",
                lambda payload: payload["constraints"][2].update(
                    target_schema="shadow"
                ),
                "0077.foreign_key:horse_profile_id:stable_horseprofile",
            ),
            (
                "check",
                lambda payload: payload["constraints"][0].update(
                    definition="CHECK (TRUE)"
                ),
                "0077.check:horse_ext_payload_sha_valid",
            ),
            (
                "check-regrouped",
                lambda payload: payload["constraints"][1].update(
                    definition=(
                        "CHECK ((((NOT ((status)::text = 'verified'::text)) OR "
                        "(NOT ((evidence_url)::text = ''::text))) AND "
                        "(NOT ((payload_sha256)::text = ''::text)) AND "
                        "(verified_at IS NOT NULL) AND (verified_by_id IS NOT NULL)))"
                    )
                ),
                "0077.check:horse_ext_verified_evidence",
            ),
            (
                "check-deferrable",
                lambda payload: payload["constraints"][0].update(
                    deferrable=True
                ),
                "0077.check:horse_ext_payload_sha_valid",
            ),
            (
                "pk-deferrable",
                lambda payload: payload["constraints"][4].update(
                    deferrable=True
                ),
                "0077.primary_keys",
            ),
            (
                "index",
                lambda payload: payload["indexes"][0].update(valid=False),
                "0077.index:horse_ext_identity_profile_idx",
            ),
            (
                "sequence",
                lambda payload: payload["sequences"].pop(),
                "0077.sequences",
            ),
            (
                "sequence-dependency",
                lambda payload: payload["sequences"][0].update(
                    dependency_type="a"
                ),
                "0077.sequences",
            ),
            (
                "sequence-surplus",
                lambda payload: payload["sequences"].append(
                    {**payload["sequences"][0], "name": "surplus_id_seq"}
                ),
                "0077.sequences",
            ),
            (
                "relation-kind",
                lambda payload: payload["relations"][0].update(kind="v"),
                "0077.relations",
            ),
        )
        for label, mutate, expected in mutations:
            with self.subTest(label=label):
                drifted = copy.deepcopy(valid)
                mutate(drifted)
                self.assertIn(
                    expected,
                    validate_racing_api_horse_staging_catalog_contract(
                        contract=drifted, migration_applied=True
                    ),
                )

        pre_migration_drift = copy.deepcopy(valid)
        pre_migration_drift["columns"] = []
        pre_migration_drift["constraints"] = []
        pre_migration_drift["indexes"] = []
        pre_migration_drift["sequences"] = []
        pre_migration_drift["relations"] = [
            {"name": "stable_horseexternalidentity_id_seq", "kind": "S"}
        ]
        self.assertEqual(
            validate_racing_api_horse_staging_catalog_contract(
                contract=pre_migration_drift,
                migration_applied=False,
            ),
            ["0077.object_presence"],
        )

    def test_shell_and_rollback_allowlists_bind_exact_0078_forward_only_policy(self):
        import json
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        preflight = (
            root / "deploy/run_historical_calendar_release_b_preflight.sh"
        ).read_text(encoding="utf-8")
        self.assertIn(f"{self.M0076})", preflight)
        self.assertIn(f"{self.M0077})", preflight)
        for relative in ("deploy/rollback.sh", "deploy/rollback_lowcost.sh"):
            rollback = (root / relative).read_text(encoding="utf-8")
            self.assertIn(
                f"RELEASE_B_EXPECTED_MIGRATION_LEAF_SET={self.M0078}", rollback
            )
            self.assertNotIn(
                f"RELEASE_B_EXPECTED_MIGRATION_LEAF_SET={self.M0076}", rollback
            )
        resume = (root / "deploy/resume_stopped_release.sh").read_text(
            encoding="utf-8"
        )
        exact_gate = f"--expected-migration-leaf-set={self.M0078}"
        self.assertIn(exact_gate, resume)
        self.assertLess(resume.index(exact_gate), resume.index('echo "resume: starting web"'))
        allowlist = json.loads(
            (root / "deploy/reviewed_release_b_rollback_migrations.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(allowlist["final_schema_leaf"], self.M0078)
        self.assertEqual(
            allowlist["schema_version"],
            "release-b-rollback-migration-allowlist/v7",
        )
        self.assertEqual(allowlist["recoverable_forward_partial_leaf"], self.M0077)
        self.assertFalse(allowlist["reverse_migration_allowed"])
        self.assertEqual(
            allowlist["reviewed_targets"],
            [],
            "generic rollback stays disabled until a whole compatible target OID is reviewed",
        )
        self.assertEqual(
            allowlist["recovery_mode"],
            "forward-only-verified-backup-restore",
        )
        self.assertFalse(allowlist["generic_code_rollback_allowed"])
        self.assertTrue(allowlist["verified_backup_restore_required"])

    def test_repository_policy_rejects_every_generic_0078_code_rollback(self):
        import subprocess
        import sys
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        result = subprocess.run(
            [
                sys.executable,
                str(root / "deploy/verify_rollback_target_migration.py"),
                "--target-oid",
                "0" * 40,
            ],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("0078 is forward-only", result.stderr)
        self.assertIn("verified backup", result.stderr)


class ReleaseBSeriesPlannerTests(TransactionTestCase):
    def setUp(self):
        self.series = RaceSeries.objects.create(
            key="release-b-series-planner",
            country_region="hong_kong",
            canonical_name_original="Release B Series Planner",
            chinese_name="Release B 系列计划",
        )

    def _event(self, *, year: int, slug: str, day: int) -> RaceEvent:
        return RaceEvent.objects.create(
            **{
                **_event_payload(year=year, slug=slug, series=self.series),
                "local_date": date(year, 1, day),
            }
        )

    def test_planner_groups_full_series_and_detects_duplicate_boundary(self):
        shifted = self._event(year=2023, slug="shifted", day=5)
        canonical = self._event(year=2024, slug="canonical", day=5)
        tail = self._event(year=2025, slug="tail", day=6)
        RaceEvent._base_manager.filter(pk=shifted.pk).update(
            local_date=date(2024, 1, 5)
        )

        from stable.services.historical_race_calendar_integrity_v2 import (
            build_release_b_series_actions,
        )

        actions = build_release_b_series_actions()
        self.assertEqual(len(actions), 1)
        action = actions[0]
        self.assertEqual(action["series_id"], self.series.pk)
        self.assertEqual(
            {row["id"] for row in action["events"]},
            {shifted.pk, canonical.pk, tail.pk},
        )
        self.assertEqual(action["mismatch_event_ids"], [shifted.pk])
        self.assertEqual(len(action["duplicate_groups"]), 1)
        duplicate_group = action["duplicate_groups"][0]
        self.assertEqual(duplicate_group["local_date"], "2024-01-05")
        self.assertEqual(duplicate_group["event_ids"], [shifted.pk, canonical.pk])
        self.assertEqual(
            set(duplicate_group["identity_sha256_by_event"]),
            {str(shifted.pk), str(canonical.pk)},
        )
        self.assertEqual(action["disposition"], "block")
        self.assertIn("reviewed_overlay_required", action["block_reasons"])

    @staticmethod
    def _official_result_refs(*, url: str, catalog_manifest: str) -> dict:
        return {
            "detail_discovery": {
                "approved_detail_sources": [
                    {
                        "url": url,
                        "source_authority": "official",
                        "source_provider": "hkjc",
                        "source_cache_identity": {"sha256": "c" * 64},
                    }
                ],
                "urls": {
                    "result_url": {
                        "url": url,
                        "source_authority": "official",
                        "source_provider": "hkjc",
                    }
                },
                "manifest_sha256": catalog_manifest,
            },
            "season_label": "2018/19" if catalog_manifest == "a" * 64 else "2017/18",
            "source_provider": "tjcis",
        }

    def test_duplicate_identity_uses_official_result_not_catalog_provenance(self):
        first = self._event(year=2023, slug="sponsorless-name", day=5)
        second = self._event(year=2024, slug="sponsored-name", day=5)
        official_url = (
            "https://racing.hkjc.com/racing/Info/Meeting/Results/English/"
            "Local/20240105/ST/8"
        )
        RaceEvent._base_manager.filter(pk=first.pk).update(
            local_date=date(2024, 1, 5),
            original_name="Jockey Club Sprint",
            source_refs=self._official_result_refs(
                url=official_url,
                catalog_manifest="a" * 64,
            ),
        )
        RaceEvent._base_manager.filter(pk=second.pk).update(
            original_name="Jockey Club Sprint [Sponsor]",
            source_refs=self._official_result_refs(
                url=official_url,
                catalog_manifest="b" * 64,
            ),
        )
        first.refresh_from_db()
        second.refresh_from_db()

        from stable.services.historical_race_calendar_integrity_v2 import (
            _duplicate_identity_sha256,
            _event_snapshot,
        )

        self.assertEqual(
            _duplicate_identity_sha256(first),
            _duplicate_identity_sha256(second),
        )
        self.assertNotEqual(
            _event_snapshot(first)["source_refs_sha256"],
            _event_snapshot(second)["source_refs_sha256"],
        )

    def test_duplicate_identity_rejects_different_official_result_url(self):
        first = self._event(year=2023, slug="first-official-race", day=5)
        second = self._event(year=2024, slug="second-official-race", day=5)
        RaceEvent._base_manager.filter(pk=first.pk).update(
            local_date=date(2024, 1, 5),
            original_name="Same display name",
            source_refs=self._official_result_refs(
                url="https://racing.hkjc.com/results/20240105/ST/7",
                catalog_manifest="a" * 64,
            ),
        )
        RaceEvent._base_manager.filter(pk=second.pk).update(
            original_name="Same display name",
            source_refs=self._official_result_refs(
                url="https://racing.hkjc.com/results/20240105/ST/8",
                catalog_manifest="a" * 64,
            ),
        )
        first.refresh_from_db()
        second.refresh_from_db()

        from stable.services.historical_race_calendar_integrity_v2 import (
            _duplicate_identity_sha256,
        )

        self.assertNotEqual(
            _duplicate_identity_sha256(first),
            _duplicate_identity_sha256(second),
        )

    def test_duplicate_identity_keeps_strict_fallback_without_official_result(self):
        first = self._event(year=2023, slug="untrusted-first", day=5)
        second = self._event(year=2024, slug="untrusted-second", day=5)
        shared_url = "https://www.tjcis.com/catalog/2024.pdf"
        RaceEvent._base_manager.filter(pk=first.pk).update(
            local_date=date(2024, 1, 5),
            original_name="Same catalog race",
            source_refs={
                "detail_discovery": {
                    "urls": {
                        "result_url": {
                            "url": shared_url,
                            "source_authority": "official",
                            "source_provider": "tjcis",
                        }
                    }
                },
                "catalog_manifest": "a" * 64,
            },
        )
        RaceEvent._base_manager.filter(pk=second.pk).update(
            original_name="Same catalog race",
            source_refs={
                "detail_discovery": {
                    "urls": {
                        "result_url": {
                            "url": shared_url,
                            "source_authority": "official",
                            "source_provider": "tjcis",
                        }
                    }
                },
                "catalog_manifest": "b" * 64,
            },
        )
        first.refresh_from_db()
        second.refresh_from_db()

        from stable.services.historical_race_calendar_integrity_v2 import (
            _duplicate_identity_sha256,
        )

        self.assertNotEqual(
            _duplicate_identity_sha256(first),
            _duplicate_identity_sha256(second),
        )

    def test_canonical_links_are_managed_not_immutable_dependencies(self):
        duplicate = self._event(year=2023, slug="duplicate", day=3)
        canonical = self._event(year=2024, slug="winner", day=4)
        actor = get_user_model().objects.create_user(username="release-b-link-reviewer")
        link = RaceEventProductCanonicalLink.objects.create(
            duplicate_event=duplicate,
            canonical_event=canonical,
            identity_sha256="a" * 64,
            manifest_sha256="b" * 64,
            approved_by=actor,
            approved_at=timezone.now(),
        )

        from stable.services.historical_race_calendar_integrity_v2 import (
            enumerate_series_ledgers,
        )

        ledgers = enumerate_series_ledgers(self.series.pk)
        self.assertEqual(
            [row["payload"]["id"] for row in ledgers["managed_canonical_links"]],
            [link.pk],
        )
        immutable_keys = set(ledgers["immutable_reverse_dependencies"])
        self.assertFalse(any("raceeventproductcanonicallink" in key for key in immutable_keys))
        self.assertEqual(
            set(ledgers),
            {
                "managed_targets_and_paths",
                "managed_canonical_links",
                "immutable_reverse_dependencies",
            },
        )

    def test_target_supersession_rejects_cross_edition_and_chains(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            validate_target_supersession_overlay,
        )

        rows = [
            {
                "id": 1,
                "race_series_id": 10,
                "year": 2024,
                "resolution_status": "superseded",
                "superseded_by_id": 2,
            },
            {
                "id": 2,
                "race_series_id": 10,
                "year": 2025,
                "resolution_status": "pending",
                "superseded_by_id": None,
            },
        ]
        with self.assertRaisesMessage(ValueError, "target_supersession_edition_mismatch"):
            validate_target_supersession_overlay(rows)

        rows[0]["year"] = 2025
        rows[1]["resolution_status"] = "superseded"
        rows[1]["superseded_by_id"] = 3
        rows.append(
            {
                "id": 3,
                "race_series_id": 10,
                "year": 2025,
                "resolution_status": "pending",
                "superseded_by_id": None,
            }
        )
        with self.assertRaisesMessage(ValueError, "target_supersession_chain_forbidden"):
            validate_target_supersession_overlay(rows)

    def test_prepare_v2_writes_blocked_series_manifest_and_review_template(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        shifted = self._event(year=2023, slug="prepare-shifted", day=5)
        self._event(year=2024, slug="prepare-canonical", day=5)
        RaceEvent._base_manager.filter(pk=shifted.pk).update(
            local_date=date(2024, 1, 5)
        )
        from stable.services.historical_race_calendar_integrity_v2 import (
            prepare_release_b_series_census,
        )

        before = RaceEvent._base_manager.count()
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            output = root / "census-v2"
            result = prepare_release_b_series_census(
                output_dir=output,
                artifact_root=root,
                all_regions=True,
            )
            manifest = json.loads((output / "manifest.json").read_text())
            review = json.loads((output / "review.template.json").read_text())
        self.assertEqual(result["series_action_count"], 1)
        self.assertEqual(manifest["schema_version"], "historical-race-calendar-integrity-manifest.v2")
        self.assertEqual(manifest["actions"][0]["disposition"], "block")
        self.assertEqual(review["schema_version"], "historical-race-calendar-integrity-review.v2")
        self.assertEqual(review["census_manifest_sha256"], "")
        self.assertEqual(
            set(review["actions"][0]),
            {"action_id", "operations", "reviewed"},
        )
        self.assertEqual(review["actions"][0]["action_id"], f"series-{self.series.pk}")
        self.assertEqual(RaceEvent._base_manager.count(), before)

    def test_management_command_exposes_prepare_v2_without_upgrading_v1(self):
        import json
        from io import StringIO
        from pathlib import Path
        from tempfile import TemporaryDirectory

        shifted = self._event(year=2023, slug="command-shifted", day=7)
        RaceEvent._base_manager.filter(pk=shifted.pk).update(
            local_date=date(2024, 1, 7)
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            output = StringIO()
            call_command(
                "repair_historical_race_calendar_integrity",
                prepare_v2=True,
                all_regions=True,
                output=str(root / "command-v2"),
                artifact_root=str(root),
                stdout=output,
            )
            result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "prepared_v2")


class ReleaseBProductionShapeFixtureTests(SimpleTestCase):
    def test_sanitized_fixture_preserves_81_to_14_conservation(self):
        import hashlib
        import json
        from pathlib import Path

        path = Path(__file__).with_name("fixtures") / "historical_calendar_release_b_census_shape.json"
        raw = path.read_bytes()
        payload = json.loads(raw)
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(),
            "59b48579c6100da2176b6dc14449fbccab55dbb220c7ca9d1522d0765503ac5e",
        )
        self.assertEqual(len(payload["series"]), 14)
        self.assertEqual(sum(row["mismatch_count"] for row in payload["series"]), 81)
        self.assertEqual(
            sum(row["duplicate_boundary_count"] for row in payload["series"]), 12
        )
        self.assertEqual(
            {row["region"] for row in payload["series"]},
            {"hong_kong", "united_kingdom"},
        )


@override_settings(HISTORICAL_RACE_BACKFILL_ENABLED=True)
class ReleaseBReviewedApplyTests(TransactionTestCase):
    def setUp(self):
        self.series = RaceSeries.objects.create(
            key="release-b-reviewed-apply",
            country_region="hong_kong",
            canonical_name_original="Release B Reviewed Apply",
            chinese_name="Release B 审核应用",
        )
        self.duplicate = RaceEvent.objects.create(
            **_event_payload(year=2023, slug="reviewed-duplicate", series=self.series)
        )
        self.canonical = RaceEvent.objects.create(
            **_event_payload(year=2024, slug="reviewed-canonical", series=self.series)
        )
        RaceEvent._base_manager.filter(pk=self.duplicate.pk).update(
            local_date=date(2024, 1, 1),
            original_name=self.canonical.original_name,
        )
        self.alias = RaceEventAlias.objects.create(
            event=self.duplicate,
            text="Release B immutable alias",
        )
        self.actor = get_user_model().objects.create_user(username="release-b-apply-actor")

    def _reviewed_action(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            build_release_b_series_actions,
        )

        action = build_release_b_series_actions()[0]
        duplicate_path = self.duplicate.public_paths.get(path_kind="canonical")
        canonical_path = self.canonical.public_paths.get(path_kind="canonical")
        duplicate_group = action["duplicate_groups"][0]
        action["disposition"] = "action"
        action["operations"] = [
            "collapse_exact_duplicate_boundary",
            "rotate_ordinary_season_chain",
        ]
        action["reviewed"] = {
            "events": [
                {
                    "id": self.duplicate.pk,
                    "year": 2024,
                    "edition_year": 2023,
                    "slug": f"release-b-tombstone-{self.duplicate.pk}",
                    "race_series_id": None,
                    "visibility_status": "draft",
                },
                {
                    "id": self.canonical.pk,
                    "year": 2024,
                    "edition_year": 2024,
                    "slug": "reviewed-canonical",
                    "race_series_id": self.series.pk,
                    "visibility_status": "draft",
                },
            ],
            "targets": [],
            "paths": [
                {
                    "id": duplicate_path.pk,
                    "event_id": self.canonical.pk,
                    "year": 2023,
                    "slug": "reviewed-duplicate",
                    "path_kind": "legacy",
                },
                {
                    "id": canonical_path.pk,
                    "event_id": self.canonical.pk,
                    "year": 2024,
                    "slug": "reviewed-canonical",
                    "path_kind": "canonical",
                },
            ],
            "canonical_links": [
                {
                    "duplicate_event_id": self.duplicate.pk,
                    "canonical_event_id": self.canonical.pk,
                    "identity_sha256": duplicate_group[
                        "identity_sha256_by_event"
                    ][str(self.duplicate.pk)],
                    "is_active": True,
                }
            ],
            "duplicate_boundaries": [
                {
                    "local_date": group["local_date"],
                    "event_ids": group["event_ids"],
                    "identity_sha256_by_event": group[
                        "identity_sha256_by_event"
                    ],
                    "survivor_event_id": self.canonical.pk,
                    "duplicate_event_ids": [self.duplicate.pk],
                    "decision": "equivalent",
                    "rationale": "人工核对同日边界并选择保留记录。",
                }
                for group in action["duplicate_groups"]
            ],
            "dependency_policies": {
                key: "retain_on_tombstone"
                for key in action["ledgers"]["immutable_reverse_dependencies"]
            },
        }
        action["block_reasons"] = []
        return action

    def test_review_rejects_non_equivalent_duplicate_boundary(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _validate_reviewed_action,
        )

        RaceEvent._base_manager.filter(pk=self.duplicate.pk).update(
            original_name="Different actual race"
        )
        action = self._reviewed_action()
        with self.assertRaisesRegex(ValueError, "not_equivalent"):
            _validate_reviewed_action(action)

    def test_review_rejects_different_source_identity_as_equivalent(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _validate_reviewed_action,
        )

        RaceEvent._base_manager.filter(pk=self.duplicate.pk).update(
            source_refs={"provider": "different-upstream", "race_id": "other"}
        )
        action = self._reviewed_action()
        with self.assertRaisesRegex(ValueError, "not_equivalent"):
            _validate_reviewed_action(action)

    def test_review_rejects_equivalent_duplicate_without_exact_tombstone_state(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _validate_reviewed_action,
        )

        action = self._reviewed_action()
        duplicate = action["reviewed"]["events"][0]
        duplicate["race_series_id"] = self.series.pk
        duplicate["visibility_status"] = "published"
        duplicate["slug"] = "still-public"
        with self.assertRaisesRegex(ValueError, "tombstone_invalid"):
            _validate_reviewed_action(action)

    def test_review_rejects_surplus_canonical_link(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _validate_reviewed_action,
        )

        action = self._reviewed_action()
        action["reviewed"]["canonical_links"].append(
            {
                "duplicate_event_id": self.canonical.pk,
                "canonical_event_id": self.duplicate.pk,
                "identity_sha256": "e" * 64,
                "is_active": True,
            }
        )
        with self.assertRaisesRegex(ValueError, "boundary_mismatch"):
            _validate_reviewed_action(action)

    def test_review_allows_multiple_duplicates_for_one_survivor(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _validate_reviewed_action,
        )

        third = RaceEvent.objects.create(
            **_event_payload(year=2022, slug="reviewed-third", series=self.series)
        )
        RaceEvent._base_manager.filter(pk=third.pk).update(
            local_date=date(2024, 1, 1),
            original_name=self.canonical.original_name,
        )
        action = self._reviewed_action()
        group = action["duplicate_groups"][0]
        third_path = third.public_paths.get(path_kind="canonical")
        action["reviewed"]["events"].append(
            {
                "id": third.pk,
                "year": 2024,
                "edition_year": 2022,
                "slug": f"release-b-tombstone-{third.pk}",
                "race_series_id": None,
                "visibility_status": "draft",
            }
        )
        action["reviewed"]["paths"].append(
            {
                "id": third_path.pk,
                "event_id": self.canonical.pk,
                "year": 2022,
                "slug": "reviewed-third",
                "path_kind": "legacy",
            }
        )
        action["reviewed"]["canonical_links"].append(
            {
                "duplicate_event_id": third.pk,
                "canonical_event_id": self.canonical.pk,
                "identity_sha256": group["identity_sha256_by_event"][str(third.pk)],
                "is_active": True,
            }
        )
        boundary = action["reviewed"]["duplicate_boundaries"][0]
        boundary["duplicate_event_ids"] = [self.duplicate.pk, third.pk]
        _validate_reviewed_action(action)

    def test_review_rejects_superseded_target_without_audit_fields(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _validate_reviewed_action,
        )

        survivor = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2023,
            country_region="hong_kong",
        )
        duplicate = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2023,
            country_region="hong_kong",
            resolution_status="superseded",
            superseded_by=survivor,
            superseded_at=timezone.now(),
            supersession_manifest_sha256="d" * 64,
        )
        action = self._reviewed_action()
        action["reviewed"]["targets"] = [
            {
                "id": survivor.pk,
                "race_series_id": self.series.pk,
                "year": 2023,
                "event_id": None,
                "resolution_status": "pending",
                "superseded_by_id": None,
                "superseded_at": None,
                "supersession_manifest_sha256": "",
            },
            {
                "id": duplicate.pk,
                "race_series_id": self.series.pk,
                "year": 2023,
                "event_id": None,
                "resolution_status": "superseded",
                "superseded_by_id": survivor.pk,
                "superseded_at": None,
                "supersession_manifest_sha256": "",
            },
        ]
        with self.assertRaisesRegex(ValueError, "audit_invalid"):
            _validate_reviewed_action(action)

    def test_review_rejects_unrelated_target_field(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _validate_reviewed_action,
        )

        target = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2023,
            country_region="hong_kong",
        )
        action = self._reviewed_action()
        action["reviewed"]["targets"] = [
            {
                "id": target.pk,
                "race_series_id": self.series.pk,
                "year": 2023,
                "event_id": None,
                "resolution_status": "pending",
                "superseded_by_id": None,
                "superseded_at": None,
                "supersession_manifest_sha256": "",
                "notes": "out of scope",
            }
        ]
        with self.assertRaisesRegex(ValueError, "target_fields_invalid"):
            _validate_reviewed_action(action)

    def test_review_rejects_imported_target_without_event(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _validate_reviewed_action,
        )

        target = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2023,
            country_region="hong_kong",
        )
        action = self._reviewed_action()
        action["reviewed"]["targets"] = [
            {
                "id": target.pk,
                "race_series_id": self.series.pk,
                "year": 2023,
                "event_id": None,
                "resolution_status": "imported",
                "superseded_by_id": None,
                "superseded_at": None,
                "supersession_manifest_sha256": "",
            }
        ]
        with self.assertRaisesRegex(ValueError, "imported_target_event_required"):
            _validate_reviewed_action(action)

    def test_verifier_rejects_published_event_without_canonical_path(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            verify_release_b_series_actions,
        )

        RaceEvent._base_manager.filter(pk=self.canonical.pk).update(
            visibility_status="published"
        )
        RaceEventPublicPath._base_manager.filter(
            event_id=self.canonical.pk, path_kind="canonical"
        ).delete()
        result = verify_release_b_series_actions(actions=[])
        self.assertFalse(result["ok"])
        self.assertIn(
            f"global_published_canonical_path_count:{self.canonical.pk}",
            result["errors"],
        )

    def test_reviewed_series_apply_tombstones_duplicate_and_preserves_legacy_path(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            apply_release_b_series_actions,
            release_b_action_scope_sha256,
            rollback_release_b_series_actions,
            verify_release_b_series_actions,
        )

        inactive_audit = RaceEventProductCanonicalLink.objects.create(
            duplicate_event=self.duplicate,
            canonical_event=self.canonical,
            identity_sha256="b" * 64,
            manifest_sha256="a" * 64,
            approved_by=self.actor,
            approved_at=timezone.now(),
            is_active=False,
        )
        action = self._reviewed_action()
        action_scope = release_b_action_scope_sha256([action])
        enter_historical_calendar_maintenance(
            manifest_sha256="d" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
        )
        result = apply_release_b_series_actions(
            actions=[action],
            manifest_sha256="d" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        self.duplicate.refresh_from_db()
        self.assertIsNone(self.duplicate.race_series_id)
        self.assertEqual(self.duplicate.year, 2024)
        self.assertEqual(self.duplicate.slug, f"release-b-tombstone-{self.duplicate.pk}")
        self.assertTrue(
            RaceEventProductCanonicalLink.objects.filter(
                duplicate_event=self.duplicate,
                canonical_event=self.canonical,
                is_active=True,
            ).exists()
        )
        self.assertTrue(
            RaceEventProductCanonicalLink.objects.filter(
                pk=inactive_audit.pk,
                is_active=False,
            ).exists()
        )
        self.assertTrue(
            self.canonical.public_paths.filter(
                year=2023,
                slug="reviewed-duplicate",
                path_kind="legacy",
            ).exists()
        )
        self.assertEqual(result["applied_series_ids"], [self.series.pk])
        self.alias.refresh_from_db()
        self.assertEqual(self.alias.event_id, self.duplicate.pk)
        verification = verify_release_b_series_actions(actions=[action])
        self.assertTrue(verification["ok"])
        rolled_back = rollback_release_b_series_actions(
            rollback_payload=result["rollback_payload"],
            manifest_sha256="d" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        self.duplicate.refresh_from_db()
        self.assertEqual(self.duplicate.year, 2023)
        self.assertEqual(self.duplicate.slug, "reviewed-duplicate")
        self.assertEqual(self.duplicate.race_series_id, self.series.pk)
        self.assertEqual(rolled_back["status"], "rolled_back")

    def test_target_reassignment_is_verified_and_rolled_back_exactly(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            apply_release_b_series_actions,
            release_b_action_scope_sha256,
            rollback_release_b_series_actions,
        )

        target = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2023,
            country_region="hong_kong",
            event=self.duplicate,
            resolution_status="imported",
        )
        action = self._reviewed_action()
        action["reviewed"]["targets"] = [
            {
                "id": target.pk,
                "race_series_id": self.series.pk,
                "year": 2023,
                "event_id": None,
                "resolution_status": "pending",
                "superseded_by_id": None,
                "superseded_at": None,
                "supersession_manifest_sha256": "",
            }
        ]
        action_scope = release_b_action_scope_sha256([action])
        enter_historical_calendar_maintenance(
            manifest_sha256="f" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
        )
        applied = apply_release_b_series_actions(
            actions=[action],
            manifest_sha256="f" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        target.refresh_from_db()
        self.assertIsNone(target.event_id)
        self.assertEqual(target.resolution_status, "pending")
        rollback_release_b_series_actions(
            rollback_payload=applied["rollback_payload"],
            manifest_sha256="f" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        target.refresh_from_db()
        self.assertEqual(target.event_id, self.duplicate.pk)
        self.assertEqual(target.resolution_status, "imported")

    def test_valid_supersession_timestamp_is_normalized_for_post_state_verification(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            apply_release_b_series_actions,
            release_b_action_scope_sha256,
            rollback_release_b_series_actions,
        )

        superseded_at = timezone.now()
        survivor = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2023,
            country_region="hong_kong",
        )
        duplicate = HistoricalRaceEventTarget.objects.create(
            race_series=self.series,
            year=2023,
            country_region="hong_kong",
            resolution_status="superseded",
            superseded_by=survivor,
            superseded_at=superseded_at,
            supersession_manifest_sha256="a" * 64,
        )
        action = self._reviewed_action()
        action["reviewed"]["targets"] = [
            {
                "id": survivor.pk,
                "race_series_id": self.series.pk,
                "year": 2023,
                "event_id": None,
                "resolution_status": "pending",
                "superseded_by_id": None,
                "superseded_at": None,
                "supersession_manifest_sha256": "",
            },
            {
                "id": duplicate.pk,
                "race_series_id": self.series.pk,
                "year": 2023,
                "event_id": None,
                "resolution_status": "superseded",
                "superseded_by_id": survivor.pk,
                "superseded_at": superseded_at.isoformat().replace("+00:00", "Z"),
                "supersession_manifest_sha256": "__RELEASE_B_MANIFEST_SHA256__",
            },
        ]
        action_scope = release_b_action_scope_sha256([action])
        enter_historical_calendar_maintenance(
            manifest_sha256="7" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
        )

        applied = apply_release_b_series_actions(
            actions=[action],
            manifest_sha256="7" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )

        self.assertTrue(applied["rollback_payload"]["after"]["sha256"])
        rolled_back = rollback_release_b_series_actions(
            rollback_payload=applied["rollback_payload"],
            manifest_sha256="7" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        self.assertEqual(rolled_back["status"], "rolled_back")

    def test_invalid_reviewed_action_rolls_back_whole_batch(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            apply_release_b_series_actions,
            release_b_action_scope_sha256,
        )

        action = self._reviewed_action()
        action["reviewed"]["events"][0]["slug"] = "reviewed-canonical"
        action_scope = release_b_action_scope_sha256([action])
        enter_historical_calendar_maintenance(
            manifest_sha256="d" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
        )
        before = list(
            RaceEvent._base_manager.filter(pk__in=(self.duplicate.pk, self.canonical.pk))
            .order_by("pk")
            .values_list("pk", "year", "slug", "race_series_id")
        )
        with self.assertRaises(ValueError):
            apply_release_b_series_actions(
                actions=[action],
                manifest_sha256="d" * 64,
                action_scope_sha256=action_scope,
                actor=self.actor,
                confirm_reviewed_artifact=True,
            )
        after = list(
            RaceEvent._base_manager.filter(pk__in=(self.duplicate.pk, self.canonical.pk))
            .order_by("pk")
            .values_list("pk", "year", "slug", "race_series_id")
        )
        self.assertEqual(after, before)

    def test_rollback_rejects_exact_post_state_drift_without_partial_restore(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            apply_release_b_series_actions,
            release_b_action_scope_sha256,
            rollback_release_b_series_actions,
        )

        action = self._reviewed_action()
        action_scope = release_b_action_scope_sha256([action])
        enter_historical_calendar_maintenance(
            manifest_sha256="e" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
        )
        applied = apply_release_b_series_actions(
            actions=[action],
            manifest_sha256="e" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        RaceEvent._base_manager.filter(pk=self.canonical.pk).update(notes="post-apply drift")
        with self.assertRaisesMessage(ValueError, "release_b_rollback_post_state_drift"):
            rollback_release_b_series_actions(
                rollback_payload=applied["rollback_payload"],
                manifest_sha256="e" * 64,
                action_scope_sha256=action_scope,
                actor=self.actor,
                confirm_reviewed_artifact=True,
            )
        self.duplicate.refresh_from_db()
        self.canonical.refresh_from_db()
        self.assertIsNone(self.duplicate.race_series_id)
        self.assertEqual(self.canonical.notes, "post-apply drift")

    def test_review_overlay_binds_census_and_emits_executable_v2_manifest(self):
        import hashlib
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from stable.services.historical_race_calendar_integrity_v2 import (
            apply_release_b_reviewed_manifest,
            prepare_release_b_series_census,
            prepare_reviewed_release_b_manifest,
            rollback_release_b_reviewed_manifest,
        )

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            census_result = prepare_release_b_series_census(
                output_dir=root / "census",
                artifact_root=root,
                all_regions=True,
            )
            action = self._reviewed_action()
            overlay = {
                "schema_version": "historical-race-calendar-integrity-review.v2",
                "status": "reviewed",
                "census_manifest_sha256": census_result["manifest_sha256"],
                "actions": [
                    {
                        "action_id": action["action_id"],
                        "operations": action["operations"],
                        "reviewed": action["reviewed"],
                    }
                ],
            }
            overlay_path = root / "review.json"
            overlay_bytes = (
                json.dumps(overlay, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            ).encode()
            overlay_path.write_bytes(overlay_bytes)
            result = prepare_reviewed_release_b_manifest(
                census_manifest_path=Path(census_result["manifest_path"]),
                expected_census_manifest_sha256=census_result["manifest_sha256"],
                review_overlay_path=overlay_path,
                expected_review_overlay_sha256=hashlib.sha256(overlay_bytes).hexdigest(),
                output_dir=root / "reviewed",
                artifact_root=root,
            )
            manifest = json.loads(Path(result["manifest_path"]).read_text())
            reviewer = get_user_model().objects.create_user(username="release-b-reviewer")
            approval = {
                "schema_version": "historical-race-calendar-integrity-approval.v2",
                "status": "approved",
                "manifest_sha256": result["manifest_sha256"],
                "action_scope_sha256": result["action_scope_sha256"],
                "approved_action_ids": [action["action_id"]],
                "approved_by": reviewer.get_username(),
                "approved_at": timezone.now().isoformat(),
                "actor": self.actor.get_username(),
            }
            approval_path = root / "approval.json"
            approval_bytes = (
                json.dumps(approval, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            ).encode()
            approval_path.write_bytes(approval_bytes)
            maintenance = {
                "schema_version": "historical-race-calendar-maintenance-evidence.v1",
                "status": "frozen",
                "manifest_sha256": result["manifest_sha256"],
                "action_scope_sha256": result["action_scope_sha256"],
                "observed_at": timezone.now().isoformat(),
                "checks": {
                    "historical_import": "stopped",
                    "reconciliation": "stopped",
                    "race_live_projection": "stopped",
                    "p0_participant": "stopped",
                },
            }
            maintenance_path = root / "maintenance.json"
            maintenance_bytes = (
                json.dumps(maintenance, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            ).encode()
            maintenance_path.write_bytes(maintenance_bytes)
            enter_historical_calendar_maintenance(
                manifest_sha256=result["manifest_sha256"],
                action_scope_sha256=result["action_scope_sha256"],
                actor=self.actor,
            )
            applied = apply_release_b_reviewed_manifest(
                manifest_path=result["manifest_path"],
                expected_manifest_sha256=result["manifest_sha256"],
                approval_path=approval_path,
                expected_approval_sha256=hashlib.sha256(approval_bytes).hexdigest(),
                maintenance_evidence_path=maintenance_path,
                expected_maintenance_evidence_sha256=hashlib.sha256(
                    maintenance_bytes
                ).hexdigest(),
                actor=self.actor,
                artifact_root=root,
                confirm_reviewed_artifact=True,
            )
            self.assertEqual(applied["status"], "verified")
            rolled_back = rollback_release_b_reviewed_manifest(
                manifest_path=result["manifest_path"],
                expected_manifest_sha256=result["manifest_sha256"],
                approval_path=approval_path,
                expected_approval_sha256=hashlib.sha256(approval_bytes).hexdigest(),
                maintenance_evidence_path=maintenance_path,
                expected_maintenance_evidence_sha256=hashlib.sha256(
                    maintenance_bytes
                ).hexdigest(),
                rollback_path=applied["rollback_path"],
                expected_rollback_sha256=applied["rollback_sha256"],
                actor=self.actor,
                artifact_root=root,
                confirm_reviewed_artifact=True,
            )
            self.assertEqual(rolled_back["status"], "rolled_back")
        self.assertEqual(manifest["schema_version"], "historical-race-calendar-integrity-manifest.v2")
        self.assertEqual(manifest["actions"][0]["disposition"], "action")
        self.assertEqual(manifest["actions"][0]["block_reasons"], [])
        self.assertEqual(result["executable_action_count"], 1)


@override_settings(HISTORICAL_RACE_BACKFILL_ENABLED=True)
class ReleaseBEditionRotationTests(TransactionTestCase):
    def setUp(self):
        self.series = RaceSeries.objects.create(
            key="release-b-edition-rotation",
            country_region="hong_kong",
            canonical_name_original="Release B Edition Rotation",
            chinese_name="Release B 届次轮转",
        )
        self.first = RaceEvent.objects.create(
            **_event_payload(year=2023, slug="rotation-first", series=self.series)
        )
        self.second = RaceEvent.objects.create(
            **_event_payload(year=2024, slug="rotation-second", series=self.series)
        )
        self.actor = get_user_model().objects.create_user(
            username="release-b-rotation-actor"
        )

    def _rotation_action(self):
        from stable.services.historical_race_calendar_integrity_v2 import _series_action

        current = _series_action(self.series.pk)
        paths = [
            {
                key: row["payload"][key]
                for key in ("id", "event_id", "year", "slug", "path_kind")
            }
            for row in current["ledgers"]["managed_targets_and_paths"]["paths"]
        ]
        return {
            **current,
            "disposition": "action",
            "block_reasons": [],
            "operations": ["rotate_ordinary_season_chain"],
            "reviewed": {
                "events": [
                    {
                        "id": self.first.pk,
                        "year": 2023,
                        "edition_year": 2024,
                        "slug": "rotation-first",
                        "race_series_id": self.series.pk,
                        "visibility_status": "draft",
                    },
                    {
                        "id": self.second.pk,
                        "year": 2024,
                        "edition_year": 2023,
                        "slug": "rotation-second",
                        "race_series_id": self.series.pk,
                        "visibility_status": "draft",
                    },
                ],
                "targets": [],
                "paths": paths,
                "canonical_links": [],
                "duplicate_boundaries": [],
                "dependency_policies": {
                    key: "retain_on_tombstone"
                    for key in current["ledgers"]["immutable_reverse_dependencies"]
                },
            },
        }

    def test_manifest_bound_rotation_avoids_intermediate_series_edition_conflict(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            apply_release_b_series_actions,
            release_b_action_scope_sha256,
            rollback_release_b_series_actions,
        )

        action = self._rotation_action()
        action_scope = release_b_action_scope_sha256([action])
        enter_historical_calendar_maintenance(
            manifest_sha256="8" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
        )

        applied = apply_release_b_series_actions(
            actions=[action],
            manifest_sha256="8" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.first.edition_year, 2024)
        self.assertEqual(self.second.edition_year, 2023)

        rolled_back = rollback_release_b_series_actions(
            rollback_payload=applied["rollback_payload"],
            manifest_sha256="8" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.first.edition_year, 2023)
        self.assertEqual(self.second.edition_year, 2024)
        self.assertEqual(rolled_back["status"], "rolled_back")

    def test_path_rotation_releases_old_canonical_before_reassignment(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _series_action,
            apply_release_b_series_actions,
            release_b_action_scope_sha256,
            rollback_release_b_series_actions,
        )

        RaceEvent._base_manager.filter(pk=self.second.pk).update(
            local_date=date(2023, 2, 1)
        )
        current = _series_action(self.series.pk)
        first_path = self.first.public_paths.get(path_kind="canonical")
        second_path = self.second.public_paths.get(path_kind="canonical")
        action = {
            **current,
            "disposition": "action",
            "block_reasons": [],
            "operations": ["rotate_ordinary_season_chain", "reassign_targets_paths"],
            "reviewed": {
                "events": [
                    {
                        "id": self.first.pk,
                        "year": 2023,
                        "edition_year": 2023,
                        "slug": f"release-b-tombstone-{self.first.pk}",
                        "race_series_id": None,
                        "visibility_status": "draft",
                    },
                    {
                        "id": self.second.pk,
                        "year": 2023,
                        "edition_year": 2024,
                        "slug": "rotation-first",
                        "race_series_id": self.series.pk,
                        "visibility_status": "draft",
                    },
                ],
                "targets": [],
                "paths": [
                    {
                        "id": first_path.pk,
                        "event_id": self.second.pk,
                        "year": 2023,
                        "slug": "rotation-first",
                        "path_kind": "canonical",
                    },
                    {
                        "id": second_path.pk,
                        "event_id": self.second.pk,
                        "year": 2024,
                        "slug": "rotation-second",
                        "path_kind": "legacy",
                    },
                ],
                "canonical_links": [],
                "duplicate_boundaries": [],
                "dependency_policies": {
                    key: "retain_on_tombstone"
                    for key in current["ledgers"]["immutable_reverse_dependencies"]
                },
            },
        }
        action_scope = release_b_action_scope_sha256([action])
        enter_historical_calendar_maintenance(
            manifest_sha256="9" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
        )

        applied = apply_release_b_series_actions(
            actions=[action],
            manifest_sha256="9" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )

        self.assertFalse(
            self.first.public_paths.filter(path_kind="canonical").exists()
        )
        self.assertTrue(
            self.second.public_paths.filter(
                pk=first_path.pk,
                year=2023,
                slug="rotation-first",
                path_kind="canonical",
            ).exists()
        )
        self.assertTrue(
            self.second.public_paths.filter(
                pk=second_path.pk,
                path_kind="legacy",
            ).exists()
        )

        rolled_back = rollback_release_b_series_actions(
            rollback_payload=applied["rollback_payload"],
            manifest_sha256="9" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        self.assertTrue(
            self.first.public_paths.filter(
                pk=first_path.pk, path_kind="canonical"
            ).exists()
        )
        self.assertTrue(
            self.second.public_paths.filter(
                pk=second_path.pk, path_kind="canonical"
            ).exists()
        )
        self.assertEqual(rolled_back["status"], "rolled_back")

    def test_exact_rollback_releases_canonical_paths_before_two_way_swap(self):
        from stable.services.historical_race_calendar_integrity_v2 import (
            _series_action,
            apply_release_b_series_actions,
            release_b_action_scope_sha256,
            rollback_release_b_series_actions,
        )

        RaceEvent._base_manager.filter(pk=self.first.pk).update(
            local_date=date(2024, 1, 1)
        )
        RaceEvent._base_manager.filter(pk=self.second.pk).update(
            local_date=date(2023, 1, 1)
        )
        current = _series_action(self.series.pk)
        first_path = self.first.public_paths.get(path_kind="canonical")
        second_path = self.second.public_paths.get(path_kind="canonical")
        action = {
            **current,
            "disposition": "action",
            "block_reasons": [],
            "operations": ["rotate_ordinary_season_chain", "reassign_targets_paths"],
            "reviewed": {
                "events": [
                    {
                        "id": self.first.pk,
                        "year": 2024,
                        "edition_year": 2024,
                        "slug": "rotation-second",
                        "race_series_id": self.series.pk,
                        "visibility_status": "draft",
                    },
                    {
                        "id": self.second.pk,
                        "year": 2023,
                        "edition_year": 2023,
                        "slug": "rotation-first",
                        "race_series_id": self.series.pk,
                        "visibility_status": "draft",
                    },
                ],
                "targets": [],
                "paths": [
                    {
                        "id": first_path.pk,
                        "event_id": self.second.pk,
                        "year": 2023,
                        "slug": "rotation-first",
                        "path_kind": "canonical",
                    },
                    {
                        "id": second_path.pk,
                        "event_id": self.first.pk,
                        "year": 2024,
                        "slug": "rotation-second",
                        "path_kind": "canonical",
                    },
                ],
                "canonical_links": [],
                "duplicate_boundaries": [],
                "dependency_policies": {
                    key: "retain_on_tombstone"
                    for key in current["ledgers"]["immutable_reverse_dependencies"]
                },
            },
        }
        action_scope = release_b_action_scope_sha256([action])
        enter_historical_calendar_maintenance(
            manifest_sha256="a" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
        )

        applied = apply_release_b_series_actions(
            actions=[action],
            manifest_sha256="a" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        self.assertEqual(first_path.pk, self.second.public_paths.get(path_kind="canonical").pk)
        self.assertEqual(second_path.pk, self.first.public_paths.get(path_kind="canonical").pk)

        rolled_back = rollback_release_b_series_actions(
            rollback_payload=applied["rollback_payload"],
            manifest_sha256="a" * 64,
            action_scope_sha256=action_scope,
            actor=self.actor,
            confirm_reviewed_artifact=True,
        )
        self.assertEqual(first_path.pk, self.first.public_paths.get(path_kind="canonical").pk)
        self.assertEqual(second_path.pk, self.second.public_paths.get(path_kind="canonical").pk)
        self.assertEqual(rolled_back["status"], "rolled_back")
