"""Parse the original SDC clock ports without starting a flow."""
import re
from pathlib import Path

def clock_ports(sdc: Path) -> list[str]:
    text = sdc.read_text(errors="replace")
    assigned = {name: value.strip().strip('"') for name, value in
                re.findall(r"(?m)^\s*set\s+(\w+)\s+([^\n]+)", text)}
    ports = []
    for line in text.splitlines():
        if "create_clock" not in line and "create_generated_clock" not in line:
            continue
        for raw in re.findall(r"\[get_ports\s+\{?([^}\]]+)\}?\]", line):
            port = raw.strip().strip('"')
            if port.startswith("$"):
                port = assigned.get(port[1:], port)
            ports.append(port)
        for variable in re.findall(r"\$(\w+)", line):
            value = assigned.get(variable, "")
            match = re.search(r"get_ports\s+\{?([^}\]]+)\}?", value)
            if match:
                port = match.group(1).strip().strip('"')
                if port.startswith("$"):
                    port = assigned.get(port[1:], port)
                ports.append(port)
    ports = sorted(set(ports))
    if not ports or any(port.startswith("$") or "get_ports" in port for port in ports):
        raise ValueError(f"Could not derive exact clock ports from {sdc}: {ports}")
    return ports
