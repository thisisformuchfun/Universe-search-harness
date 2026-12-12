import io
from importlib.util import find_spec
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import dr4_control as dr4
from harness2.universe.connectors.public_archives import ArchiveError, ArchiveResult

BH1 = dr4.CONTROLS["BH1"]
DR4 = "4373465352415301633"  # synthetic, intentionally differs by one


def match(dr4_id=DR4, probable=True, dr3_id=BH1):
    return {"source_id": dr4_id, "dr3_source_id": dr3_id, "probable_match": probable,
            "angular_distance": 1.2, "magnitude_difference": 0.01}


def curated(name="Gaia-BH1"):
    return {"source_id": DR4, "gaia_black_hole_name": name,
            "special_solution_flag": True, "solution_type": "Orbital", "subtype": "test"}


def orbit(**updates):
    row = {x: 0.1 for x in dr4.ORBIT_FIELDS}
    row.update(source_id=DR4, solution_type="Orbital", subtype="test",
               correlations=[0.0] * 66, bit_index=8191)
    row.update(updates)
    return row


def xml(sid):
    return f'''<VOTABLE><RESOURCE><TABLE><FIELD name="source_id" datatype="long"/>
    <DATA><TABLEDATA><TR><TD>{sid}</TD></TR></TABLEDATA></DATA></TABLE></RESOURCE></VOTABLE>'''.encode()


class DR4ControlTests(unittest.TestCase):
    def test_crossmatch_lossless_and_only_probable(self):
        self.assertEqual(dr4.mapped_id([match(), match("2", False)], BH1), DR4)
        for bad in [[], [match(), match("2")], [match(DR4, False)], [match(dr3_id="2")],
                    [match(float(DR4))], [match()] * dr4.LIMIT]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dr4.mapped_id(bad, BH1)

    def test_curated_identifier_requires_exact_name_and_source_id(self):
        for name in ("Gaia-BH1", "  gaia-bh1  ", "Gaia   BH1"):
            with self.subTest(name=name):
                self.assertTrue(dr4.confirm_control([curated(name)], DR4, "BH1"))
        for name in ("Gaia-BH2", "Gaia-BH10", "candidate Gaia-BH1", "Gaia_BH1"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                dr4.confirm_control([curated(name)], DR4, "BH1")
        with self.assertRaisesRegex(ValueError, "unexpected source ID"):
            dr4.confirm_control([dict(curated(), source_id=BH1)], DR4, "BH1")

    def test_no_dr3_covariance_reuse_even_when_lengths_match(self):
        preview = dr4.orbit_preview([orbit()], DR4)[0]
        self.assertTrue(preview["has_photocentre_inputs"])
        self.assertTrue(preview["covariance"]["finite_triangle"])
        self.assertEqual(preview["covariance"]["status"], "PARAMETER_ORDER_UNVERIFIED")
        bad = dr4.orbit_preview([orbit(parallax=-1, correlations=[None] * 66)], DR4)[0]
        self.assertFalse(bad["has_photocentre_inputs"])
        self.assertFalse(bad["covariance"]["finite_triangle"])

    def test_probe_uses_mapped_identifier_for_orbit_and_epoch(self):
        connector = Mock()
        connector.tap.side_effect = [ArchiveResult([match()], {"raw_sha256": "map"}),
                                     ArchiveResult([curated()], {"raw_sha256": "identity"}),
                                     ArchiveResult([orbit()], {"raw_sha256": "orbit"})]
        epoch = Mock(return_value={"row_count": 3})
        report = dr4.probe("BH1", connector, epoch)
        self.assertEqual(report["status"], "ACQUIRED_NEEDS_SCIENCE_REVIEW")
        self.assertFalse(report["science_ready"])
        self.assertIn(f"dr3_source_id = {BH1}", connector.tap.call_args_list[0].args[1])
        self.assertIn(f"source_id = {DR4}", connector.tap.call_args_list[1].args[1])
        self.assertIn(f"source_id = {DR4}", connector.tap.call_args_list[2].args[1])
        epoch.assert_called_once_with(connector, DR4)

    def test_archive_error_never_falls_back_or_runs_other_stages(self):
        connector = Mock()
        connector.tap.side_effect = ArchiveError("HTTP 429")
        epoch = Mock()
        report = dr4.probe("BH1", connector, epoch)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["stages"]["map"]["error"], "HTTP 429")
        connector.tap.assert_called_once()
        epoch.assert_not_called()

    def test_wrong_curated_identity_never_reaches_orbit(self):
        connector = Mock()
        connector.tap.side_effect = [ArchiveResult([match()], {}),
                                     ArchiveResult([curated("Gaia-BH2")], {})]
        epoch = Mock()
        report = dr4.probe("BH1", connector, epoch)
        self.assertEqual(report["stages"]["identity"]["status"], "BLOCKED")
        self.assertEqual(connector.tap.call_count, 2)
        epoch.assert_not_called()

    def test_epoch_unavailable_preserves_mapping_and_orbit(self):
        connector = Mock()
        connector.tap.side_effect = [ArchiveResult([match()], {}), ArchiveResult([curated()], {}),
                                     ArchiveResult([orbit()], {})]
        report = dr4.probe("BH1", connector, Mock(side_effect=TimeoutError("archive busy")))
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["stages"]["orbit"]["status"], "OK")
        self.assertEqual(report["stages"]["epoch"]["status"], "BLOCKED")

    def test_epoch_tabledata_plain_and_zipped(self):
        for payload in (xml(DR4), self.zipped(xml(DR4))):
            self.assertEqual(dr4.epoch_rows(payload, DR4)["row_count"], 1)

    @staticmethod
    def zipped(payload):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("epoch.xml", payload)
        return stream.getvalue()

    def test_explicit_prerelease_rejected_in_live_mode(self):
        prerelease = xml(DR4).replace(b"<TABLE>", b'<TABLE><PARAM name="release" value="Gaia DR4_RC3"/>')
        self.assertEqual(dr4.epoch_rows(prerelease, DR4)["reported_release"], "Gaia DR4_RC3")
        with self.assertRaisesRegex(ValueError, "unexpected epoch release"):
            dr4.epoch_rows(prerelease, DR4, required_release="Gaia DR4")

    def test_binary_external_stream_declined_before_parser(self):
        v = (b'<VOTABLE><RESOURCE><TABLE><FIELD name="source_id" datatype="long"/>'
             b'<DATA><BINARY2><STREAM href="https://example.com/" encoding="base64"/>'
             b'</BINARY2></DATA></TABLE></RESOURCE></VOTABLE>')
        with self.assertRaisesRegex(ValueError, "inlined base64"):
            dr4.epoch_rows(v, DR4)

    @unittest.skipUnless(find_spec("astropy"), "install requirements-dr4-control.txt for BINARY2")
    def test_binary2_keeps_signed_int64_ids_and_rejects_mixed_or_float(self):
        import numpy as np
        from astropy.io.votable import from_table, writeto
        from astropy.table import Table

        def payload(ids):
            stream = io.BytesIO()
            writeto(from_table(Table({"source_id": ids})), stream, tabledata_format="binary2")
            return stream.getvalue()

        data = self.zipped(payload(np.array([int(DR4)] * 2, dtype="int64")))
        result = dr4.epoch_rows(data, DR4)
        self.assertEqual((result["serialization"], result["row_count"]), ("BINARY2", 2))
        with self.assertRaisesRegex(ValueError, "different source"):
            dr4.epoch_rows(payload(np.array([int(DR4), int(BH1)], dtype="int64")), DR4)
        with self.assertRaisesRegex(ValueError, "signed 64-bit"):
            dr4.epoch_rows(payload(np.array([float(DR4)])), DR4)

    def test_epoch_wrong_source_html_error_and_size(self):
        rejected = [xml(BH1), b"<html><body>Busy</body></html>",
                    xml(DR4).replace(b"<RESOURCE>", b'<RESOURCE><INFO name="QUERY_STATUS" value="ERROR"/>'),
                    self.zipped(b"0" * (dr4.CAP + 1)),
                    '<!DOCTYPE VOTABLE [<!ENTITY bad "fake">]>'.encode("utf-16") + xml(DR4)]
        for payload in rejected:
            with self.assertRaises((ValueError, ArchiveError)):
                dr4.epoch_rows(payload, DR4)


if __name__ == "__main__":
    unittest.main()
