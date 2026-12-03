import json
import subprocess

import pytest

import test_cgp_config as t

VEP = "stage-eggd_vep"
UPSTREAM_VCF = {"$dnanexus_link": {"stage": "stage-vcf_normaliser", "outputField": "output_vcf"}}


@pytest.fixture
def config():
    return {
        "version": "1.0.0",
        "executables": {
            "app-sentieon": {"name": "sentieon", "inputs": {}},
            "workflow-atlas": {
                "name": "atlas_main_workflow",
                "inputs": {
                    "stage-eggd_vep.panel_bed": {"$dnanexus_link": "file-bed"},
                    "stage-eggd_vep.buffer_size": 1000,
                    "stage-picard.stringency": "silent",
                },
            },
            "workflow-msi": {
                "name": "msi_tmb",
                "inputs": {
                    "stage-eggd_pyTMB.vcf": {
                        "$dnanexus_link": {"analysis": "analysis_3", "stage": VEP, "field": "annotated_vcf"}
                    }
                },
            },
        },
    }


class TestParseVersion:
    def test_orders_numerically(self):
        assert t.parse_version("1.10.0") > t.parse_version("1.9.0")

    def test_strips_v_prefix(self):
        assert t.parse_version("v2.0.1") == (2, 0, 1)


class TestContainsLink:
    def test_nested_in_list(self):
        value = [{"$dnanexus_link": {"job": "analysis_1", "field": "x"}}]
        assert t.contains_link(value, {"job"})

    def test_bare_file_link_is_not_a_job_link(self):
        assert not t.contains_link({"$dnanexus_link": "file-xxx"}, {"job", "analysis"})

    def test_project_file_link_is_not_a_stage_link(self):
        value = {"$dnanexus_link": {"project": "project-x", "id": "file-x"}}
        assert not t.contains_link(value, {"stage", "outputField"})


class TestContainsUpstreamLink:
    @pytest.mark.parametrize("value", [
        {"$dnanexus_link": {"job": "analysis_4", "field": "out"}},
        {"$dnanexus_link": {"analysis": "analysis_5", "stage": "stage-x", "field": "f"}},
        {"$dnanexus_link": {"stage": "stage-fgbio", "outputField": "clipped_bam"}},
        {"$dnanexus_link": "INPUT-SAMPLESHEET"},
        [{"$dnanexus_link": "file-x"}, {"$dnanexus_link": {"job": "j", "field": "f"}}],
    ])
    def test_upstream(self, value):
        assert t.contains_upstream_link(value)

    @pytest.mark.parametrize("value", [
        {"$dnanexus_link": "file-x"},
        {"$dnanexus_link": {"project": "project-x", "id": "file-x"}},
        [{"$dnanexus_link": "file-x"}],
        "atlas", 250, True,
    ])
    def test_fixed(self, value):
        assert not t.contains_upstream_link(value)


class TestContainsPlaceholder:
    @pytest.mark.parametrize("value", ["INPUT-SAMPLE-NAME", ["a", "INPUT-R1"], {"x": {"y": "INPUT-dx_project_name"}}])
    def test_found(self, value):
        assert t.contains_placeholder(value)

    @pytest.mark.parametrize("value", ["sample", 5, True, None, {"x": "OUTPUT-"}])
    def test_not_found(self, value):
        assert not t.contains_placeholder(value)


class TestFindVepWorkflow:
    def test_finds_workflow_with_stage_inputs(self, config):
        # msi workflow only links *to* the VEP stage so shouldn't match
        assert t.find_vep_workflow(config, VEP) == "workflow-atlas"

    def test_exits_if_none(self, config):
        del config["executables"]["workflow-atlas"]
        with pytest.raises(SystemExit):
            t.find_vep_workflow(config, VEP)

    def test_exits_if_ambiguous(self, config):
        config["executables"]["workflow-other"] = {"inputs": {"stage-eggd_vep.x": 1}}
        with pytest.raises(SystemExit):
            t.find_vep_workflow(config, VEP)


class TestBuildVepInputs:
    def stage(self, **inputs):
        return {"id": VEP, "executable": "app-vep", "input": {"vcf": UPSTREAM_VCF, **inputs}}

    def test_config_overrides_workflow_defaults(self, config):
        inputs = t.build_vep_inputs(
            self.stage(buffer_size=500, flag=True),
            config["executables"]["workflow-atlas"]["inputs"], VEP, "project-a:file-b",
        )
        assert inputs["buffer_size"] == 1000
        assert inputs["flag"] is True
        assert inputs["panel_bed"] == {"$dnanexus_link": "file-bed"}

    def test_ignores_other_stage_inputs(self, config):
        inputs = t.build_vep_inputs(
            self.stage(), config["executables"]["workflow-atlas"]["inputs"], VEP, "project-a:file-b",
        )
        assert "stringency" not in inputs

    def test_upstream_link_replaced_with_test_vcf(self, config):
        inputs = t.build_vep_inputs(self.stage(), {}, VEP, "project-a:file-b")
        assert inputs["vcf"] == {"$dnanexus_link": {"project": "project-a", "id": "file-b"}}

    def test_does_not_modify_stage(self):
        stage = self.stage()
        t.build_vep_inputs(stage, {}, VEP, "project-a:file-b")
        assert stage["input"]["vcf"] == UPSTREAM_VCF

    def test_exits_if_no_upstream_link(self):
        with pytest.raises(SystemExit):
            t.build_vep_inputs({"input": {"buffer_size": 1}}, {}, VEP, "project-a:file-b")

    def test_handles_stage_with_no_bound_inputs(self):
        with pytest.raises(SystemExit):
            t.build_vep_inputs({"input": None}, {}, VEP, "project-a:file-b")


class TestBuildWorkbookInputs:
    VCF = {"$dnanexus_link": {"job": "job-vep", "field": "annotated_vcf"}}

    def config_inputs(self):
        return {
            "vcfs": {"$dnanexus_link": {"job": "analysis_4", "field": "out"}},
            "additional_files": [{"$dnanexus_link": {"analysis": "analysis_5", "stage": "s", "field": "f"}}],
            "additional_sheet_names": "msi_tmb",
            "images": {"$dnanexus_link": {"analysis": "analysis_8", "stage": "s", "field": "png"}},
            "image_sizes": "856:675",
            "image_sheet_names": "plot",
            "sample_name": "INPUT-SAMPLE-NAME",
            "samplesheet": {"$dnanexus_link": "INPUT-SAMPLESHEET"},
            "stage_output": {"$dnanexus_link": {"stage": "stage-x", "outputField": "y"}},
            "static_files": [{"$dnanexus_link": "file-a"}, {"$dnanexus_link": "file-b"}],
            "m_codes": {"$dnanexus_link": {"project": "project-x", "id": "file-x"}},
            "summary": "atlas",
        }

    def test_vcfs_replaced_with_vep_output(self):
        inputs, _ = t.build_workbook_inputs(self.config_inputs(), self.VCF)
        assert inputs["vcfs"] == [self.VCF]

    def test_drops_linked_inputs_and_their_dependents(self):
        inputs, dropped = t.build_workbook_inputs(self.config_inputs(), self.VCF)
        for key in ["additional_files", "additional_sheet_names", "images", "image_sizes", "image_sheet_names"]:
            assert key not in inputs
            assert key in dropped

    @pytest.mark.parametrize("key", ["sample_name", "samplesheet", "stage_output"])
    def test_drops_inputs_not_available_outside_conductor(self, key):
        inputs, dropped = t.build_workbook_inputs(self.config_inputs(), self.VCF)
        assert key not in inputs and key in dropped

    def test_keeps_static_inputs(self):
        inputs, _ = t.build_workbook_inputs(self.config_inputs(), self.VCF)
        assert inputs["summary"] == "atlas"
        assert len(inputs["static_files"]) == 2
        assert inputs["m_codes"] == {"$dnanexus_link": {"project": "project-x", "id": "file-x"}}

    def test_does_not_modify_config(self):
        config_inputs = self.config_inputs()
        t.build_workbook_inputs(config_inputs, self.VCF)
        assert config_inputs == self.config_inputs()


class TestFindChangedConfig:
    @pytest.fixture
    def repo(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        def git(*args):
            subprocess.run(["git", *args], check=True, capture_output=True)

        git("init", "-b", "main")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "test")
        (tmp_path / "assay_configs" / "CGP").mkdir(parents=True)
        (tmp_path / "assay_configs" / "CEN").mkdir(parents=True)
        self.write(tmp_path, "CGP/cgp_v1.0.0.json", "1.0.0")
        git("add", ".")
        git("commit", "-m", "base")
        git("checkout", "-b", "feature")
        return tmp_path, git

    @staticmethod
    def write(root, rel, version):
        (root / "assay_configs" / rel).write_text(json.dumps({"version": version}))

    def test_no_change(self, repo):
        assert t.find_changed_config("main") is None

    def test_ignores_other_assays(self, repo):
        root, git = repo
        self.write(root, "CEN/cen_v1.0.0.json", "1.0.0")
        git("add", ".")
        git("commit", "-m", "cen")
        assert t.find_changed_config("main") is None

    def test_picks_highest_version(self, repo):
        root, git = repo
        self.write(root, "CGP/cgp_v1.10.0.json", "1.10.0")
        self.write(root, "CGP/cgp_v1.9.0.json", "1.9.0")
        git("add", ".")
        git("commit", "-m", "new")
        assert str(t.find_changed_config("main")) == "assay_configs/CGP/cgp_v1.10.0.json"

    def test_ignores_deleted_config(self, repo):
        root, git = repo
        git("rm", "assay_configs/CGP/cgp_v1.0.0.json")
        git("commit", "-m", "rm")
        assert t.find_changed_config("main") is None
