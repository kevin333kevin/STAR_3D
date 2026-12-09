from pathlib import Path
import subprocess
import tempfile
import unittest


class PhysicalOnlyExemptionTest(unittest.TestCase):
    def test_only_explicit_physical_classes_without_signal_pins_are_exempt(self):
        helper = Path(__file__).with_name("fresh_liberty_coverage.tcl")
        with tempfile.TemporaryDirectory(prefix="liberty-exemption-") as directory:
            script = Path(directory) / "test.tcl"
            script.write_text("""source [lindex $argv 0]
proc master {method} {
  if {$method eq "getType"} {return $::kind}
  if {$method eq "getMTerms"} {return $::terms}
}
proc pg {method} {return POWER}
proc signal {method} {return SIGNAL}
foreach {kind terms expected} {
    CORE_SPACER {} 1 CORE_WELLTAP {pg} 1 ENDCAP_PRE {pg} 1
    CORE_SPACER {pg signal} 0 COVER_BUMP {signal} 0
    CORE_TIEHIGH {signal} 0 CORE {signal} 0 BLOCK {} 0 CORE {} 0
} {
  set actual [expr {[fresh_liberty_exemption master] ne ""}]
  if {$actual != $expected} {error "Incorrect exemption for $kind / $terms"}
}
""")
            result = subprocess.run(["tclsh", str(script), str(helper)], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
