#!/usr/bin/env python3
"""
Test a changed CGP assay config by running eggd_vep and
eggd_generate_variant_workbook on DNAnexus against a known test VCF.

- The VEP executable (and its bound inputs / instance type) are taken
  from the eggd_vep stage of the Atlas main workflow named in the
  config, so the version tested is the version the config will run.
- Inputs set in the config for that stage (stage-eggd_vep.*) override
  the workflow defaults.
- Any VEP input linked to an upstream stage (i.e. the VCF from
  vcf_normaliser) is replaced with the test VCF.
- eggd_generate_variant_workbook is run with the config inputs, taking
  the VEP annotated VCF as `vcfs`. Inputs that link to other conductor
  analyses (MSI/TMB, CNV) can't be resolved outside a real run, so
  they are dropped along with their sheet name / image size inputs.

Required environment variables:
    DNANEXUS_API_TOKEN  - DNAnexus API token (agent/service account)
    DX_TEST_PROJECT     - project-xxx to run the test jobs in
    DX_TEST_VCF         - project-xxx:file-xxx test VCF used as VEP input
Optional:
    BASE_REF            - git ref to diff against (default origin/main)
    VEP_STAGE_ID        - workflow stage ID of VEP (default stage-eggd_vep)
    RUN_LABEL           - label used for job names (and default output folder)
    DX_OUTPUT_FOLDER    - folder in DX_TEST_PROJECT for the job outputs
                          (default /conductor_config_ci/<RUN_LABEL>)
    OUTPUT_DIR          - local dir to download outputs to (default outputs)
    DRY_RUN             - if "true", print job inputs but don't run jobs
    DX_REFERENCE_WORKBOOK - project-xxx:file-xxx workbook to compare against;
                          downloaded to REFERENCE_DIR (default reference)
"""

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

CGP_DIR = "assay_configs/CGP"
WORKBOOK_NAME = "eggd_generate_variant_workbook"
JOB_ID_FILE = Path("dx_job_ids.txt")

# workbook inputs that only make sense alongside the inputs they describe
WORKBOOK_DEPENDENT_INPUTS = {
    "additional_files": ["additional_sheet_names"],
    "images": ["image_sizes", "image_sheet_names"],
}


def log(msg):
    print(msg, flush=True)


def gh_summary(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as fh:
            fh.write(text + "\n")


def parse_version(version):
    return tuple(int(x) for x in version.lstrip("v").split("."))


def find_changed_config(base_ref):
    """Return the path of the highest-version CGP config changed vs base_ref"""
    diff = subprocess.run(
        [
            "git",
            "diff",
            "--name-only",
            "--diff-filter=AMR",
            f"{base_ref}...HEAD",
            "--",
            CGP_DIR,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()

    configs = [Path(f) for f in diff if f.endswith(".json")]

    if not configs:
        return None

    return max(
        configs,
        key=lambda p: parse_version(json.loads(p.read_text())["version"]),
    )


def contains_link(value, keys):
    """True if value contains a $dnanexus_link dict with any of keys"""
    if isinstance(value, dict):
        link = value.get("$dnanexus_link")
        if isinstance(link, dict) and keys & link.keys():
            return True
        return any(contains_link(v, keys) for v in value.values())
    if isinstance(value, list):
        return any(contains_link(v, keys) for v in value)
    return False


def contains_upstream_link(value):
    """
    True if value contains a $dnanexus_link to the output of another
    stage/job/analysis, i.e. anything that isn't a fixed file reference
    ({"$dnanexus_link": "file-xxx"} or {"project": ..., "id": "file-xxx"})
    """
    if isinstance(value, dict):
        if "$dnanexus_link" in value:
            link = value["$dnanexus_link"]
            if isinstance(link, dict):
                return "id" not in link
            return not str(link).startswith("file-")
        return any(contains_upstream_link(v) for v in value.values())
    if isinstance(value, list):
        return any(contains_upstream_link(v) for v in value)
    return False


def contains_placeholder(value):
    """True if value contains a conductor INPUT-* placeholder"""
    if isinstance(value, str):
        return value.startswith("INPUT-")
    if isinstance(value, dict):
        return any(contains_placeholder(v) for v in value.values())
    if isinstance(value, list):
        return any(contains_placeholder(v) for v in value)
    return False


def find_vep_workflow(config, stage_id):
    """Return the workflow ID in the config that configures the VEP stage"""
    prefix = f"{stage_id}."
    matches = [
        exe
        for exe, details in config["executables"].items()
        if exe.startswith("workflow-")
        and any(k.startswith(prefix) for k in details.get("inputs", {}))
    ]

    if len(matches) != 1:
        sys.exit(
            f"Expected exactly one workflow in the config with {prefix}* "
            f"inputs, found: {matches}"
        )

    return matches[0]


def build_vep_inputs(stage, config_inputs, stage_id, test_vcf):
    """
    Merge the workflow stage's bound inputs with the config overrides
    and replace upstream stage links with the test VCF
    """
    inputs = copy.deepcopy(stage.get("input") or {})

    prefix = f"{stage_id}."
    for key, value in config_inputs.items():
        if key.startswith(prefix):
            inputs[key[len(prefix) :]] = copy.deepcopy(value)

    project, file_id = test_vcf.split(":")
    vcf_link = {"$dnanexus_link": {"project": project, "id": file_id}}

    replaced = []
    for key, value in list(inputs.items()):
        if contains_link(value, {"stage", "outputField"}):
            inputs[key] = vcf_link
            replaced.append(key)

    if not replaced:
        sys.exit(
            f"No input on {stage_id} links to an upstream stage, so can't "
            "work out which input should take the test VCF"
        )

    log(f"Test VCF used for VEP input(s): {', '.join(replaced)}")

    return inputs


def build_workbook_inputs(config_inputs, vep_vcf_link):
    """
    Take the config workbook inputs, drop any that won't exist outside a
    full conductor run (outputs of other stages/analyses, or INPUT-*
    placeholders) plus the inputs that describe them, and point vcfs
    at the VEP output
    """
    inputs = copy.deepcopy(config_inputs)
    dropped = []

    for key, value in config_inputs.items():
        if key == "vcfs" or key not in inputs:
            continue
        if contains_upstream_link(value) or contains_placeholder(value):
            del inputs[key]
            dropped.append(key)
            for dependent in WORKBOOK_DEPENDENT_INPUTS.get(key, []):
                if inputs.pop(dependent, None) is not None:
                    dropped.append(dependent)

    inputs["vcfs"] = [vep_vcf_link]

    if dropped:
        log(
            "Dropped workbook inputs not available outside a full conductor "
            f"run: {', '.join(dropped)}"
        )

    return inputs, dropped


def run_and_wait(dxpy, executable, inputs, name, folder, project, extra):
    log(f"\nRunning {name} ({executable}) with inputs:")
    log(json.dumps(inputs, indent=2))

    handler = dxpy.get_handler(executable)
    job = handler.run(
        inputs,
        project=project,
        folder=folder,
        name=name,
        priority="high",
        **extra,
    )

    with JOB_ID_FILE.open("a") as fh:
        fh.write(job.get_id() + "\n")

    log(f"Started {job.get_id()}, waiting for it to finish...")
    gh_summary(f"- {name}: `{job.get_id()}`")

    try:
        job.wait_on_done()
    except dxpy.exceptions.DXJobFailureError as err:
        sys.exit(f"{name} failed: {err}")

    log(f"{job.get_id()} done")

    return job


def download_outputs(dxpy, job, project, out_dir):
    """Download every file output of a job into out_dir"""
    out_dir.mkdir(parents=True, exist_ok=True)

    def file_ids(value):
        if isinstance(value, list):
            for v in value:
                yield from file_ids(v)
        elif dxpy.is_dxlink(value):
            yield dxpy.get_dxlink_ids(value)[0]

    for value in job.describe()["output"].values():
        for file_id in file_ids(value):
            dx_file = dxpy.DXFile(file_id, project=project)
            name = dx_file.describe()["name"]
            log(f"Downloading {name}")
            dxpy.download_dxfile(dx_file, out_dir / name, project=project)


def download_reference(dxpy, reference, ref_dir):
    """Download the reference workbook to compare the new one against"""
    project, file_id = reference.split(":")
    dx_file = dxpy.DXFile(file_id, project=project)
    name = dx_file.describe()["name"]
    ref_dir.mkdir(parents=True, exist_ok=True)
    log(f"Downloading reference workbook {name}")
    dxpy.download_dxfile(dx_file, ref_dir / name, project=project)


def main():
    base_ref = os.environ.get("BASE_REF", "origin/main")
    stage_id = os.environ.get("VEP_STAGE_ID", "stage-eggd_vep")
    project = os.environ["DX_TEST_PROJECT"]
    test_vcf = os.environ["DX_TEST_VCF"]
    label = os.environ.get("RUN_LABEL", "local")
    out_dir = Path(os.environ.get("OUTPUT_DIR", "outputs"))
    dry_run = os.environ.get("DRY_RUN", "false").lower() == "true"
    reference = os.environ.get("DX_REFERENCE_WORKBOOK", "")
    ref_dir = Path(os.environ.get("REFERENCE_DIR", "reference"))

    for name, value in (
        ("DX_TEST_VCF", test_vcf),
        ("DX_REFERENCE_WORKBOOK", reference),
    ):
        if value and ":" not in value:
            sys.exit(f"{name} must be project-qualified: project-xxx:file-xxx")

    config_path = find_changed_config(base_ref)
    if not config_path:
        log(f"No CGP config changed vs {base_ref}, nothing to test")
        return

    config = json.loads(config_path.read_text())
    log(f"Testing {config_path} (v{config['version']})")
    gh_summary(
        f"## CGP config test\n\nConfig: `{config_path}` v{config['version']}\n"
    )

    import dxpy

    dxpy.set_security_context(
        {
            "auth_token_type": "Bearer",
            "auth_token": os.environ["DNANEXUS_API_TOKEN"],
        }
    )
    log(f"Authenticated to DNAnexus as {dxpy.api.system_whoami()['id']}")

    # VEP: resolve executable + defaults from the Atlas main workflow stage
    workflow_id = find_vep_workflow(config, stage_id)
    workflow_name = config["executables"][workflow_id]["name"]
    workflow = dxpy.api.workflow_describe(workflow_id)
    stage = next((s for s in workflow["stages"] if s["id"] == stage_id), None)

    if not stage:
        sys.exit(f"{workflow_id} ({workflow_name}) has no stage {stage_id}")

    vep_exe = stage["executable"]
    vep_name = dxpy.describe(vep_exe)
    vep_label = f"{vep_name['name']} v{vep_name.get('version', '')}".strip()
    log(f"VEP from {workflow_name} ({workflow_id}): {vep_label} ({vep_exe})")
    gh_summary(
        f"VEP: {vep_label} (`{vep_exe}`) from {workflow_name}"
        f" (`{workflow_id}`)\n"
    )

    vep_inputs = build_vep_inputs(
        stage, config["executables"][workflow_id]["inputs"], stage_id, test_vcf
    )

    vep_extra = {}
    if stage.get("systemRequirements"):
        vep_extra["system_requirements"] = stage["systemRequirements"]

    # workbook: app ID + inputs from the config
    workbook = [
        (exe, d)
        for exe, d in config["executables"].items()
        if d.get("name") == WORKBOOK_NAME
    ]
    if len(workbook) != 1:
        sys.exit(f"Expected exactly one {WORKBOOK_NAME} in config")
    workbook_exe, workbook_cfg = workbook[0]

    folder = os.environ.get(
        "DX_OUTPUT_FOLDER", f"/conductor_config_ci/{label}"
    )

    if dry_run:
        placeholder = {
            "$dnanexus_link": {"job": "<vep job>", "field": "annotated_vcf"}
        }
        wb_inputs, _ = build_workbook_inputs(
            workbook_cfg["inputs"], placeholder
        )
        log("\nDRY RUN - VEP inputs:\n" + json.dumps(vep_inputs, indent=2))
        log(
            f"\nDRY RUN - {workbook_exe} inputs:\n"
            + json.dumps(wb_inputs, indent=2)
        )
        return

    dxpy.api.project_new_folder(project, {"folder": folder, "parents": True})
    gh_summary(f"Output folder: `{project}:{folder}`\n\nJobs:")

    vep_job = run_and_wait(
        dxpy,
        vep_exe,
        vep_inputs,
        f"{label}_eggd_vep",
        folder,
        project,
        vep_extra,
    )

    wb_inputs, dropped = build_workbook_inputs(
        workbook_cfg["inputs"], vep_job.get_output_ref("annotated_vcf")
    )
    if dropped:
        gh_summary(
            "\nWorkbook inputs dropped (need other conductor analyses): "
            f"`{'`, `'.join(dropped)}`\n"
        )

    workbook_job = run_and_wait(
        dxpy,
        workbook_exe,
        wb_inputs,
        f"{label}_{WORKBOOK_NAME}",
        folder,
        project,
        {},
    )

    download_outputs(dxpy, workbook_job, project, out_dir)
    gh_summary("\nWorkbook downloaded and attached as a workflow artifact.")

    if reference:
        download_reference(dxpy, reference, ref_dir)


if __name__ == "__main__":
    main()
