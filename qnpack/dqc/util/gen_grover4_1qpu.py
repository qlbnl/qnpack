"""
Generate grover_4_1qpu.txt: 4-qubit Grover on a single QPU (server_0).

Target: |1011>, 3 Grover iterations (optimal for N=16, M=1).
Uses pytket-dqc single-server placement so the output is in the same
dist_commands format as the existing 2QPU/3QPU files.

Run:  conda run -n test_ns python gen_grover4_1qpu.py
Output: ../commands/grover_4_1qpu.txt
"""
import os, sys

try:
    from pytket import Circuit, OpType
    from pytket.qasm import circuit_from_qasm_str
    from pytket_dqc.placement import Placement
    from pytket_dqc import Distribution
    from pytket_dqc.circuits import HypergraphCircuit
    from pytket_dqc.networks import NISQNetwork
    from pytket_dqc.utils import DQCPass
    from pytket_dqc.distributors import PartitioningAnnealing
except ImportError as e:
    sys.exit(f"Import error: {e}\nRun in test_ns conda env.")

# ── Grover QASM (single qreg, no ancilla needed for 4q) ──────────────────────
# For 4 qubits we can implement CCCZ without ancilla using basic decomposition:
# CCCZ = on q[0..3] with q[3] as target, using CZ + CCX decomposition.
# We use the simpler form: standard CCX ladder but no ancilla for 4q.
#
# 4-qubit Grover with target |1011> (q0=1, q1=0, q2=1, q3=1), 3 iterations.
# Oracle = CCCZ (phase flip on |1111> after X on target-0 bit).
# Diffusion = standard Grover diffusion operator.

QASM_4Q_GROVER = """\
OPENQASM 2.0;
include "qelib1.inc";
qreg q[6];
// creg c[4];  // removed — netsquid handles measurements

// Initial superposition on data qubits q[0..3]
h q[0];
h q[1];
h q[2];
h q[3];

// ─── Grover Iteration 1 ──────────────────────────────────────────────────────
// Oracle for |1011>: flip phase of |1011>.
// Apply X on q[1] (bit=0 position) to map |1011> -> |1111>
x q[1];
// CCCZ on q[0],q[1],q[2],q[3] (phase flip |1111>)
// Using ancilla q[4] via CCX ladder:
h q[3];
ccx q[0], q[1], q[4];
ccx q[2], q[4], q[3];
ccx q[0], q[1], q[4];
h q[3];
// Restore q[1]
x q[1];

// Diffusion operator
h q[0]; h q[1]; h q[2]; h q[3];
x q[0]; x q[1]; x q[2]; x q[3];
h q[3];
ccx q[0], q[1], q[4];
ccx q[2], q[4], q[3];
ccx q[0], q[1], q[4];
h q[3];
x q[0]; x q[1]; x q[2]; x q[3];
h q[0]; h q[1]; h q[2]; h q[3];

// ─── Grover Iteration 2 ──────────────────────────────────────────────────────
x q[1];
h q[3];
ccx q[0], q[1], q[4];
ccx q[2], q[4], q[3];
ccx q[0], q[1], q[4];
h q[3];
x q[1];

h q[0]; h q[1]; h q[2]; h q[3];
x q[0]; x q[1]; x q[2]; x q[3];
h q[3];
ccx q[0], q[1], q[4];
ccx q[2], q[4], q[3];
ccx q[0], q[1], q[4];
h q[3];
x q[0]; x q[1]; x q[2]; x q[3];
h q[0]; h q[1]; h q[2]; h q[3];

// ─── Grover Iteration 3 ──────────────────────────────────────────────────────
x q[1];
h q[3];
ccx q[0], q[1], q[4];
ccx q[2], q[4], q[3];
ccx q[0], q[1], q[4];
h q[3];
x q[1];

h q[0]; h q[1]; h q[2]; h q[3];
x q[0]; x q[1]; x q[2]; x q[3];
h q[3];
ccx q[0], q[1], q[4];
ccx q[2], q[4], q[3];
ccx q[0], q[1], q[4];
h q[3];
x q[0]; x q[1]; x q[2]; x q[3];
h q[0]; h q[1]; h q[2]; h q[3];

// (measurements handled by netsquid via measure_qubits config)
"""

def main():
    out_dir = os.path.join(os.path.dirname(__file__), "..", "commands")
    out_file = os.path.join(out_dir, "grover_4_1qpu.txt")

    print("Building 4-qubit Grover circuit (target |1011>, 3 iterations)...")
    circ = circuit_from_qasm_str(QASM_4Q_GROVER, maxwidth=16)
    print(f"  Original: {circ.n_qubits} qubits, {circ.n_gates} gates")
    print(f"  Qubits: {[str(q) for q in circ.qubits]}")

    # Single server network — all 6 qubits on server 0
    server_size = circ.n_qubits
    network = NISQNetwork(
        [[0, 1], [0, 2]],
        {0: list(range(server_size)),
         1: list(range(server_size, 2 * server_size)),
         2: list(range(2 * server_size, 3 * server_size))}
    )

    DQCPass().apply(circ)
    print(f"  After DQCPass: {circ.n_qubits} qubits, {circ.n_gates} gates")

    # For 1QPU: no distribution needed. Map q[i] -> server_0[i] directly.
    # Data qubits: q[0..3] (server_0[0..3]), Ancilla: q[4..5] (server_0[4..5])
    commands = circ.get_commands()
    print(f"  Local commands (1QPU): {len(commands)}")

    # Build qubit name substitution: 'q[i]' -> 'server_0[i]'
    # str(cmd) gives e.g. "Rz(1.0) q[0] ;" — replace qubit names
    import re

    def cmd_to_str(cmd):
        raw = str(cmd).strip().rstrip(';').strip()
        # Replace 'q[i]' with 'server_0[i]' for all i
        result = re.sub(r'\bq\[(\d+)\]', r'server_0[\1]', raw)
        # pytket uses comma-separated qubits: normalize spacing
        result = re.sub(r'\s+', ' ', result).strip()
        return result

    # measure_qubits: data qubits only (q[0..3] on server_0)
    measure_qubits = {1: [20, 21, 22, 23]}
    print(f"  measure_qubits = {measure_qubits}")
    print(f"  Entanglement ops: 0")

    with open(out_file, "w") as f:
        f.write(f"Distributed Circuit: <tket::Circuit, qubits=6, gates={len(commands)}>\n")
        f.write(f"Total commands: {len(commands)}\n")
        f.write(f"N_QUBITS: 4\n")
        f.write(f"N_QPUs: 1qpu\n")
        f.write(f"Entanglement ops: 0\n")
        f.write(f"Servers used: ['server_0']\n")
        f.write(f"measure_qubits: {measure_qubits}\n")
        f.write(f"# orig_order q[0]..q[3] on server_0, target |1011>\n")
        f.write(f"# Data: server_0[0..3] -> QPU1 ns_pos 20..23\n")
        f.write(f"# Ancilla: server_0[4..5] (not measured)\n")
        f.write("=" * 60 + "\n\n")
        for i, cmd in enumerate(commands):
            f.write(f"{i}: {cmd_to_str(cmd)};\n")

    print(f"\nSaved {len(commands)} commands to {out_file}")
    print(f"\nmeasure_qubits for YAML: \"{measure_qubits}\"")


if __name__ == "__main__":
    main()
