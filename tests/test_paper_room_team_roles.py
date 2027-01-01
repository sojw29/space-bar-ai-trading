from dataclasses import FrozenInstanceError
import unittest

from agents.analysis_team_roles import ROLES, SOURCE_KEYS, Role
from agents.multi_agent_v26 import AGENTS
from agents.paper_room_advisors import FEATURES


class TeamRoleTests(unittest.TestCase):
    def test_order_and_identity(self):
        expected = (
            "ATLAS", "NOVA", "CHART", "WHALE", "PULSE", "QUANT", "FLOW",
            "HUNTER", "STRATEGY", "SHIELD", "DEVIL", "EXECUTOR", "AUDITOR",
            "MEMORY", "SECRETARY",
        )
        self.assertEqual(tuple(ROLES), expected)
        for name, role in ROLES.items():
            with self.subTest(role=name):
                self.assertIsInstance(role, Role)
                self.assertEqual(role.name, name)
                self.assertEqual(role.id, f"organization:{name}")
                with self.assertRaises(FrozenInstanceError):
                    role.authority = "변경 시도"

    def test_metadata_and_collaboration_graph(self):
        for name, role in ROLES.items():
            with self.subTest(role=name):
                for text in (role.title, role.specialty, role.assignment,
                             role.algorithm, role.authority):
                    self.assertRegex(text, "[가-힣]")
                for values in (role.sources, role.tools, role.collaborators, role.legacy):
                    self.assertIsInstance(values, tuple)
                    self.assertEqual(len(values), len(set(values)))
                    for value in values:
                        self.assertIsInstance(value, str)
                        self.assertTrue(value.strip())
                self.assertTrue(role.tools)
                self.assertTrue(role.collaborators)
                self.assertLessEqual(set(role.collaborators), ROLES.keys() - {name})

    def test_first_opinion_permissions(self):
        # Changes to private history, ledger or peer visibility need explicit review.
        expected_readers = {
            "bars": {"ATLAS", "CHART", "QUANT", "FLOW", "HUNTER", "STRATEGY",
                     "SHIELD", "DEVIL", "EXECUTOR"},
            "news": {"NOVA", "PULSE", "SECRETARY"},
            "macro": {"NOVA"},
            "onchain": {"WHALE"},
            "flow": {"FLOW"},
            "universe": {"HUNTER"},
            "statistics": {"QUANT", "STRATEGY", "DEVIL"},
            "risk": {"ATLAS", "SHIELD", "DEVIL", "EXECUTOR"},
            "ledger": {"SHIELD", "EXECUTOR", "AUDITOR", "SECRETARY"},
            "outcomes": {"AUDITOR"},
            "memory": {"MEMORY"},
        }
        self.assertEqual(SOURCE_KEYS, expected_readers.keys())
        for role in ROLES.values():
            self.assertTrue(role.sources)
            self.assertLessEqual(set(role.sources), SOURCE_KEYS)
        for source, readers in expected_readers.items():
            actual = {name for name, role in ROLES.items() if source in role.sources}
            self.assertEqual(actual, readers, source)

    def test_legacy_ids_are_scoped_by_source_and_function(self):
        old_roles = {
            "v26": AGENTS, "daily": FEATURES,
            "v233": ("ATLAS", "QUANT", "GUARDIAN", "COMMANDER"),
            "meeting": ("ATLAS", "QUANT", "GUARDIAN", "COMMANDER"),
        }
        known = {f"{prefix}:{name}" for prefix, names in old_roles.items()
                 for name in names}
        mapped = {source for role in ROLES.values() for source in role.legacy}
        self.assertEqual(mapped, known)
        self.assertTrue(mapped.isdisjoint(role.id for role in ROLES.values()))
        # V26 PULSE only computes price momentum. It cannot serve as news evidence.
        self.assertIn("v26:PULSE", ROLES["CHART"].legacy)
        self.assertNotIn("v26:PULSE", ROLES["PULSE"].legacy)
        self.assertIn("v26:ATLAS", ROLES["CHART"].legacy)
        self.assertNotIn("v26:ATLAS", ROLES["ATLAS"].legacy)
        self.assertIn("meeting:COMMANDER", ROLES["ATLAS"].legacy)
        self.assertIn("v26:APEX", ROLES["SHIELD"].legacy)
