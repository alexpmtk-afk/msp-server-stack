"""Exercise the complete read-optimization release, without a live integration."""
import importlib.util,json,shutil,tempfile,unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
GUIDES=('SIG015_PERSISTENT_READ_TRANSPORT.md','SIG015_READ_THROUGHPUT.md','SIG015_INITIAL_READ_REUSE.md','SIG015_COMPANY_READ_REUSE.md')
REFS=('sig015-persistent-read-transport.md','sig015-read-throughput.md','sig015-initial-read-reuse.md','sig015-company-read-reuse.md')
MODULES=('runtime.py','live.py','distribution_balance.py','persistent_reads.py','stock_read_budget.py','initial_read_reuse.py','read_retry.py','company_read_reuse.py')


class OptimizationReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        script=ROOT/'apps/hermes/msp_signals_skill/scripts/check_sig015_release.py'
        spec=importlib.util.spec_from_file_location('_optimization_release',script)
        assert spec is not None and spec.loader is not None
        self.release=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.release)
        files=['config/msp-data/semantics/sig015_zero_stock_cards.json','apps/hermes/msp_signals_skill/SKILL.md']
        files+=['docs/signals/'+n for n in GUIDES]+['apps/hermes/msp_signals_skill/references/'+n for n in REFS]
        files+=['apps/msp_sig015_test/'+n for n in MODULES]
        for name in files:
            dest=self.root/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(ROOT/name,dest)

    def verify(self,installed=None):return self.release.verify_read_optimizations(self.root,installed)

    def installed(self):
        dest=self.root/'installed';dest.mkdir()
        for name in MODULES:shutil.copy2(self.root/'apps/msp_sig015_test'/name,dest/name)
        (dest/'settings.json').write_text(json.dumps(dict(persistent_read_transport=True,stock_read_budget=True,initial_read_reuse=True,company_read_reuse=True,stock_read_retry=True,distribution_slice_reads=24)))
        return dest

    def test_complete_source_and_actual_runtime_are_verified(self):
        result=self.verify(self.installed())
        self.assertEqual(len(result['rules']),4);self.assertEqual(len(result['runtime_sha256']),len(MODULES))
        self.assertTrue(result['installed_runtime_verified'])

    def test_missing_optimization_module_blocks_release(self):
        (self.root/'apps/msp_sig015_test/initial_read_reuse.py').unlink()
        with self.assertRaises((ValueError,FileNotFoundError)):self.verify()

    def test_missing_phase_guide_blocks_release(self):
        (self.root/'docs/signals'/GUIDES[0]).unlink()
        with self.assertRaises((ValueError,FileNotFoundError)):self.verify()

    def test_different_installed_code_blocks_release(self):
        installed=self.installed();(installed/'initial_read_reuse.py').write_text('# unrelated older implementation\n')
        with self.assertRaisesRegex(ValueError,'runtime'):self.verify(installed)

    def test_reference_mismatch_blocks_release(self):
        (self.root/'apps/hermes/msp_signals_skill/references'/REFS[2]).write_text('outdated instructions')
        with self.assertRaisesRegex(ValueError,'reference'):self.verify()

    def test_removed_independent_control_blocks_release(self):
        path=self.root/'config/msp-data/semantics/sig015_zero_stock_cards.json';sem=json.loads(path.read_text())
        sem['initial_read_reuse']['fresh_ozon_control_required']=False;path.write_text(json.dumps(sem))
        with self.assertRaisesRegex(ValueError,'fresh_ozon_control_required'):self.verify()

    def test_disabled_installed_feature_blocks_release(self):
        installed=self.installed();path=installed/'settings.json';data=json.loads(path.read_text());data['initial_read_reuse']=False;path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError,'initial_read_reuse'):self.verify(installed)

    def test_non_boolean_installed_feature_blocks_release(self):
        installed=self.installed();path=installed/'settings.json';data=json.loads(path.read_text());data['stock_read_budget']='yes';path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError,'stock_read_budget'):self.verify(installed)


if __name__=='__main__':unittest.main()
