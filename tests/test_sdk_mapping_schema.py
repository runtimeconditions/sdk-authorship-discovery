from __future__ import annotations

import copy
import os
import tempfile
import unittest
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schemas" / "runtimeconditions.sdk-mapping.schema.yaml"
MAPPING_KIND = "RuntimeConditionsSDKMapping"
YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
SKIPPED_DIRECTORIES = {"node_modules", "wheelhouse", "build", "dist", "__pycache__"}

# Files that declare the mapping kind but are not the compact mapping the schema describes.
# They stay listed, with the reason, until they move to the compact shape or to another kind.
NOT_COVERED = {
    "authorship/kubernetes-go-verification-runner/results/observed-sdk-mapping.yaml": (
        "carries observation evidence (status, traceStatus, observed, sequences) beside the rules"
    ),
    "authorship/kubernetes-python/mappings/runtimeconditions.sdk-mapping.yaml": (
        "earlier research format (dependencies, operations) without compact rules"
    ),
    "authorship/nats-go/mappings/runtimeconditions.sdk-mapping.yaml": (
        "earlier research format (dependencies, go) without compact rules"
    ),
    "authorship/nats-python/mappings/runtimeconditions.sdk-mapping.yaml": (
        "earlier research format (dependencies, operations) without compact rules"
    ),
}


def load_yaml(path: Path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=YAML_LOADER)


def mapping_documents(root: Path = ROOT) -> dict[str, dict]:
    """Every YAML document under root whose parsed kind is the mapping kind, keyed by file path.

    The kind is read from the parsed document, so quoting or a trailing comment does not hide a file.
    """
    found = {}
    for directory, subdirectories, names in os.walk(root):
        subdirectories[:] = sorted(
            name for name in subdirectories if not name.startswith(".") and name not in SKIPPED_DIRECTORIES
        )
        for name in sorted(names):
            if not name.endswith((".yaml", ".yml")):
                continue
            path = Path(directory) / name
            text = path.read_text(encoding="utf-8", errors="replace")
            if MAPPING_KIND not in text:
                continue
            relative = path.relative_to(root).as_posix()
            try:
                documents = list(yaml.load_all(text, Loader=YAML_LOADER))
            except yaml.YAMLError as error:
                raise AssertionError(f"{relative} names the mapping kind but is not valid YAML: {error}") from error
            mappings = [doc for doc in documents if isinstance(doc, dict) and doc.get("kind") == MAPPING_KIND]
            for index, document in enumerate(mappings):
                found[relative if len(mappings) == 1 else f"{relative}#{index}"] = document
    return found


def describe(error) -> str:
    # The default messages for these keywords start with the whole instance.
    if error.validator == "oneOf":
        return f"must match exactly one of {error.validator_value}"
    if error.validator == "not":
        return f"must not match {error.validator_value}"
    return error.message if len(error.message) <= 300 else error.message[:300] + "..."


def schema_problems(validator: Draft202012Validator, document) -> list[str]:
    problems = []
    for error in sorted(validator.iter_errors(document), key=lambda item: [str(part) for part in item.absolute_path]):
        location = "/".join(str(part) for part in error.absolute_path) or "<document>"
        problems.append(f"{location}: {describe(error)}")
    return problems


def consistency_problems(document: dict) -> list[str]:
    """Checks across rules that a schema cannot express. Expects a schema-valid document."""
    problems = []
    rule_ids: set[str] = set()
    selectors: set[tuple] = set()
    produced_by: dict[str, str] = {}
    parent_surface: dict[str, str] = {}
    for rule in document["rules"]:
        rule_id = rule["id"]
        method = rule["match"]["method"]
        receiver = method["receiver"]
        receiver_surface = method.get("receiverSurface", "")
        if rule_id in rule_ids:
            problems.append(f"duplicate rule id {rule_id}")
        rule_ids.add(rule_id)
        selector = (receiver["package"], receiver["name"], receiver.get("pointer", False), method["name"], receiver_surface)
        if selector in selectors:
            problems.append(f"{rule_id}: same receiver, method and surface as an earlier rule")
        selectors.add(selector)
        positions = [argument["position"] for argument in method.get("arguments", [])]
        if len(positions) != len(set(positions)):
            problems.append(f"{rule_id}: an argument position is constrained twice")
        if any(position >= method["argumentCount"] for position in positions):
            problems.append(f"{rule_id}: an argument position is outside argumentCount")
        surface = rule.get("produces", {}).get("surface")
        if surface is not None:
            if surface in produced_by:
                problems.append(f"{rule_id}: surface {surface} is already produced by {produced_by[surface]}")
            produced_by[surface] = rule_id
            parent_surface[surface] = receiver_surface
    for rule in document["rules"]:
        receiver_surface = rule["match"]["method"].get("receiverSurface")
        if receiver_surface and receiver_surface not in produced_by:
            problems.append(f"{rule['id']}: receiverSurface {receiver_surface} is not produced by any rule")
    for surface in parent_surface:
        seen = set()
        current = surface
        while current:
            if current in seen:
                problems.append(f"surface {surface} depends on itself")
                break
            seen.add(current)
            current = parent_surface.get(current, "")
    return problems


def reference_mapping() -> dict:
    """A small valid mapping: a root call that produces a surface, then a call on that surface."""
    return {
        "apiVersion": "runtimeconditions.io/sdk-mapping/v1alpha1",
        "kind": "RuntimeConditionsSDKMapping",
        "metadata": {"name": "example-sdk.example-api", "version": "0.1.0"},
        "sdk": {"ecosystem": "go", "package": "example.com/sdk", "language": "go"},
        "extension": {"id": "https://example.com/extensions/example/0.1.0/runtimeconditions.extension.yaml"},
        "rules": [
            {
                "id": "things-client",
                "match": {
                    "method": {
                        "receiver": {"package": "example.com/sdk", "name": "Client", "pointer": True},
                        "name": "Things",
                        "root": True,
                        "argumentCount": 1,
                        "arguments": [{"position": 0, "kind": "nonEmptyString"}],
                    }
                },
                "produces": {"surface": "things-client"},
            },
            {
                "id": "things-list",
                "match": {
                    "method": {
                        "receiver": {"package": "example.com/sdk", "name": "ThingInterface"},
                        "name": "List",
                        "receiverSurface": "things-client",
                        "argumentCount": 2,
                        "arguments": [
                            {
                                "position": 1,
                                "kind": "emptyOrFalseBoolFields",
                                "type": {"package": "example.com/sdk/meta", "name": "ListOptions"},
                                "fields": ["Watch"],
                            }
                        ],
                    }
                },
                "condition": {
                    "writes": [
                        {"target": "kind", "value": "example.api"},
                        {"target": "interface.type", "value": "api"},
                        {"target": "interface.operations[]", "value": {"verb": "list", "resource": "things"}},
                    ]
                },
            },
        ],
    }


REMOVE = object()


def edited(*edits: tuple[tuple, object]) -> dict:
    """Returns the reference mapping with each (path, value) applied; REMOVE deletes the key."""
    document = reference_mapping()
    for path, value in edits:
        target = document
        for part in path[:-1]:
            target = target[part]
        if value is REMOVE:
            del target[path[-1]]
        else:
            target[path[-1]] = value
    return document


ROOT_METHOD = ("rules", 0, "match", "method")
LIST_METHOD = ("rules", 1, "match", "method")
ROOT_ARGUMENT = (*ROOT_METHOD, "arguments", 0)
LIST_ARGUMENT = (*LIST_METHOD, "arguments", 0)
LIST_WRITE = ("rules", 1, "condition", "writes", 0)
OPTIONS_TYPE = {"package": "example.com/sdk/meta", "name": "ListOptions"}

MALFORMED_MAPPINGS = {
    "unknown top-level field": edited((("sequences",), [])),
    "another apiVersion": edited((("apiVersion",), "runtimeconditions.io/v1alpha1")),
    "another kind": edited((("kind",), "RuntimeConditionsProfile")),
    "missing sdk": edited((("sdk",), REMOVE)),
    "metadata version that is not a release version": edited((("metadata", "version"), "latest")),
    "extra metadata field": edited((("metadata", "semanticSha256"), "0" * 64)),
    "extension id that is not an https identifier": edited((("extension", "id"), "kubernetes-api")),
    "extra extension field": edited((("extension", "version"), "0.1.0")),
    "rule without an output": edited((("rules", 1, "condition"), REMOVE)),
    "rule with two outputs": edited((("rules", 1, "produces"), {"surface": "lists"})),
    "rule with an evidence field": edited((("rules", 1, "status"), "verified")),
    "root rule with a receiver surface": edited(((*ROOT_METHOD, "receiverSurface"), "things-client")),
    "root rule that writes a condition": edited(
        (("rules", 0, "produces"), REMOVE),
        (("rules", 0, "condition"), {"writes": [{"target": "kind", "value": "example.api"}]}),
    ),
    "later rule without a receiver surface": edited(((*LIST_METHOD, "receiverSurface"), REMOVE)),
    "receiver without a package": edited(((*LIST_METHOD, "receiver", "package"), REMOVE)),
    "negative argument count": edited(((*LIST_METHOD, "argumentCount"), -1)),
    "unknown argument kind": edited(((*ROOT_ARGUMENT, "kind"), "anyString")),
    "nonEmptyString with a type": edited(((*ROOT_ARGUMENT, "type"), OPTIONS_TYPE)),
    "emptyComposite without a type": edited(
        ((*LIST_ARGUMENT, "kind"), "emptyComposite"),
        ((*LIST_ARGUMENT, "fields"), REMOVE),
        ((*LIST_ARGUMENT, "type"), REMOVE),
    ),
    "emptyComposite with fields": edited(((*LIST_ARGUMENT, "kind"), "emptyComposite")),
    "emptyOrFalseBoolFields without fields": edited(((*LIST_ARGUMENT, "fields"), REMOVE)),
    "unexported guard field": edited(((*LIST_ARGUMENT, "fields"), ["watch"])),
    "repeated guard field": edited(((*LIST_ARGUMENT, "fields"), ["Watch", "Watch"])),
    "condition without writes": edited((("rules", 1, "condition", "writes"), [])),
    "write without a value": edited(((*LIST_WRITE, "value"), REMOVE)),
    "write with a list value": edited(((*LIST_WRITE, "value"), ["example.api"])),
    "write target that is not a path": edited(((*LIST_WRITE, "target"), "interface..type")),
}


def inconsistent_mappings() -> dict[str, dict]:
    second_client = copy.deepcopy(reference_mapping()["rules"][0])
    second_client["id"] = "things-client-again"
    second_client["match"]["method"]["name"] = "OtherThings"
    twice = reference_mapping()
    twice["rules"].append(second_client)

    same_selector = reference_mapping()
    same_selector["rules"].append({**copy.deepcopy(same_selector["rules"][1]), "id": "things-list-again"})

    cyclic = reference_mapping()
    for rule_id, surface, receiver_surface in (("first", "first", "second"), ("second", "second", "first")):
        cyclic["rules"].append(
            {
                "id": rule_id,
                "match": {
                    "method": {
                        "receiver": {"package": "example.com/sdk", "name": "Client"},
                        "name": rule_id.title(),
                        "receiverSurface": receiver_surface,
                        "argumentCount": 0,
                    }
                },
                "produces": {"surface": surface},
            }
        )

    return {
        "duplicate rule id": edited((("rules", 1, "id"), "things-client")),
        "surface produced twice": twice,
        "same receiver, method and surface twice": same_selector,
        "receiver surface that no rule produces": edited(((*LIST_METHOD, "receiverSurface"), "missing-client")),
        "surfaces that depend on each other": cyclic,
        "argument position outside the argument count": edited(((*LIST_ARGUMENT, "position"), 2)),
        "argument position constrained twice": edited(
            ((*LIST_METHOD, "arguments"), [{"position": 0, "kind": "nonEmptyString"}] * 2)
        ),
    }


class SDKMappingSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = load_yaml(SCHEMA_PATH)
        cls.validator = Draft202012Validator(cls.schema)
        cls.documents = mapping_documents()
        cls.covered = {name: doc for name, doc in cls.documents.items() if name not in NOT_COVERED}

    def test_schema_is_a_valid_draft_2020_12_schema(self) -> None:
        Draft202012Validator.check_schema(self.schema)

    def test_mapping_files_are_discovered(self) -> None:
        self.assertTrue(self.covered, "no compact SDK mapping files were found")
        missing = sorted(set(NOT_COVERED) - set(self.documents))
        self.assertEqual([], missing, "NOT_COVERED lists files that no longer declare the mapping kind")

    def test_discovery_reads_the_parsed_kind(self) -> None:
        files = {
            "plain.yaml": "kind: RuntimeConditionsSDKMapping\n",
            "double-quoted.yaml": 'kind: "RuntimeConditionsSDKMapping"\n',
            "single-quoted.yml": "kind: 'RuntimeConditionsSDKMapping'\n",
            "commented.yaml": "kind: RuntimeConditionsSDKMapping  # compact\n",
            "nested/indented.yaml": "apiVersion: v1\nkind:   RuntimeConditionsSDKMapping\n",
            "other-kind.yaml": "# not a RuntimeConditionsSDKMapping\nkind: RuntimeConditionsProfile\n",
            "only-mentioned.yaml": "note: see RuntimeConditionsSDKMapping\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            for name, text in files.items():
                path = Path(directory) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            found = set(mapping_documents(Path(directory)))
        self.assertEqual(
            {"plain.yaml", "double-quoted.yaml", "single-quoted.yml", "commented.yaml", "nested/indented.yaml"},
            found,
        )

    def test_covered_mappings_satisfy_the_schema(self) -> None:
        for name, document in self.covered.items():
            with self.subTest(mapping=name):
                self.assertEqual([], schema_problems(self.validator, document))

    def test_covered_mappings_are_internally_consistent(self) -> None:
        for name, document in self.covered.items():
            if schema_problems(self.validator, document):
                continue
            with self.subTest(mapping=name):
                self.assertEqual([], consistency_problems(document))

    def test_not_covered_files_still_differ_from_the_schema(self) -> None:
        for name, reason in NOT_COVERED.items():
            if name not in self.documents:
                continue
            with self.subTest(mapping=name):
                self.assertTrue(
                    schema_problems(self.validator, self.documents[name]),
                    f"{name} now satisfies the schema; remove it from NOT_COVERED (was: {reason})",
                )

    def test_reference_mapping_is_valid(self) -> None:
        self.assertEqual([], schema_problems(self.validator, reference_mapping()))
        self.assertEqual([], consistency_problems(reference_mapping()))

    def test_schema_rejects_malformed_mappings(self) -> None:
        for label, document in MALFORMED_MAPPINGS.items():
            with self.subTest(case=label):
                self.assertTrue(schema_problems(self.validator, document), f"schema accepted: {label}")

    def test_consistency_check_rejects_inconsistent_mappings(self) -> None:
        for label, document in inconsistent_mappings().items():
            with self.subTest(case=label):
                self.assertEqual([], schema_problems(self.validator, document), "case must be schema-valid")
                self.assertTrue(consistency_problems(document), f"consistency check accepted: {label}")


if __name__ == "__main__":
    unittest.main()
