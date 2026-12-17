"""
gen_qaoa4_commands.py
─────────────────────────────────────────────────────────────────────────────
Generate 4-qubit QAOA (MaxCut, ring C4) dist_commands files for 1, 2, and
3 QPUs using pytket-dqc, following the same approach as basic_usage.ipynb.

Key fix vs. the old generate_dist_circuit.py:
  Uses distribution.get_qubit_mapping() (the public API) to determine which
  server_X[k] each original qubit q[j] lands on.  This avoids the broken
  assumption that server_X[idx] preserves the original qubit index.

Output files:
  commands/qaoa_4_1qpu.txt
  commands/qaoa_4_2qpu.txt
  commands/qaoa_4_3qpu.txt

Printed at the end:
  measure_qubits string for each QPU count → paste into parameters.yml

Usage:
  cd <repo>/qnpack
  python -m qnpack.dqc.util.gen_qaoa4_commands
  # or
  python qnpack/dqc/util/gen_qaoa4_commands.py
"""

import os
import sys

try:
    from pytket.qasm import circuit_from_qasm_str
    from pytket_dqc.networks import NISQNetwork
    from pytket_dqc.utils import DQCPass
    from pytket_dqc.distributors import PartitioningAnnealing
except ImportError as e:
    print(f"Error: {e}")
    print("Requires pytket and pytket-dqc to be installed.")
    sys.exit(1)

# ── Resolve the commands directory relative to this file ──────────────────────
_HERE = os.path.dirname(os.path.abspath(__file__))
COMMANDS_DIR = os.path.join(_HERE, "..", "commands")
os.makedirs(COMMANDS_DIR, exist_ok=True)


# ─────────────────────────────────────────────────────────────────────────────
# 1.  QAOA QASM GENERATOR  (no measurement — pytket-dqc drops classical regs)
# ─────────────────────────────────────────────────────────────────────────────

def generate_qaoa_qasm(n_qubits, edges, gammas, betas):
    """Return OpenQASM 2.0 string for a p-layer QAOA circuit (no measure)."""
    if len(gammas) != len(betas):
        raise ValueError("gammas and betas must have the same length")

    p = len(gammas)
    lines = [
        "OPENQASM 2.0;",
        'include "qelib1.inc";',
        f"qreg q[{n_qubits}];",
        f"creg c[{n_qubits}];",   # kept for QASM validity; dropped by pytket-dqc
        "// Initial superposition",
    ]
    for i in range(n_qubits):
        lines.append(f"h q[{i}];")

    for layer, (gamma, beta) in enumerate(zip(gammas, betas)):
        lines.append(f"\n// --- Layer {layer + 1} ---")
        lines.append("// Cost Hamiltonian (MaxCut ZZ)")
        for i, j in edges:
            lines.append(f"cx q[{i}], q[{j}];")
            lines.append(f"rz({-gamma}) q[{j}];")   # rz(-gamma) per convention
            lines.append(f"cx q[{i}], q[{j}];")
        lines.append("// Mixer Hamiltonian")
        for i in range(n_qubits):
            lines.append(f"rx({2 * beta}) q[{i}];")

    # NOTE: measurements intentionally omitted — pytket-dqc ignores classical
    # registers, and the sim reads results via measure_qubits config instead.
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# 2.  MEASURE-QUBIT DERIVATION  via get_qubit_mapping()
# ─────────────────────────────────────────────────────────────────────────────
DATA_REGION_START = 20   # first qubit memory slot used for data in netsquid

def derive_measure_qubits(distribution, orig_data_qubits):
    """
    Use Distribution.get_qubit_mapping() to build the measure_qubits dict
    needed by the netsquid simulator.

    Parameters
    ----------
    distribution : Distribution
    orig_data_qubits : list[Qubit]
        The data qubits of the *original* circuit (before DQCPass), in
        logical order q[0], q[1], …

    Returns
    -------
    measure_qubits : dict  {qpu_id (int, 1-based): [netsquid_pos, …]}
    orig_order     : list  [(qpu_id, ns_pos)] aligned with orig_data_qubits
                     — lets callers know the per-qubit ordering for reordering.
    """
    qubit_mapping = distribution.get_qubit_mapping()

    measure_qubits = {}
    orig_order = []

    for orig_q in orig_data_qubits:
        if orig_q not in qubit_mapping:
            raise KeyError(
                f"Original qubit {orig_q} not found in get_qubit_mapping(). "
                f"Available: {list(qubit_mapping.keys())}"
            )
        hw_q = qubit_mapping[orig_q]
        # hw_q.reg_name is e.g. "server_0", hw_q.index[0] is the per-server counter
        server_id  = int(hw_q.reg_name.split("_")[1])   # 0-indexed
        local_idx  = hw_q.index[0]

        qpu_id  = server_id + 1                         # 1-indexed for netsquid
        ns_pos  = DATA_REGION_START + local_idx

        measure_qubits.setdefault(qpu_id, []).append(ns_pos)
        orig_order.append((qpu_id, ns_pos))

    return measure_qubits, orig_order


# ─────────────────────────────────────────────────────────────────────────────
# 3.  SAVE COMMAND FILE
# ─────────────────────────────────────────────────────────────────────────────

def save_commands(dist_circ, n_qpu, measure_qubits, orig_order, out_dir):
    commands = dist_circ.get_commands()
    filename = f"qaoa_4_{n_qpu}qpu.txt"
    filepath = os.path.join(out_dir, filename)

    entanglement_ops = sum(
        1 for cmd in commands if "starting_process" in str(cmd)
    )

    with open(filepath, "w") as f:
        f.write(f"Distributed Circuit: {dist_circ}\n")
        f.write(f"Total commands: {len(commands)}\n")
        f.write(f"N_QUBITS: 4\n")
        f.write(f"N_QPUs: {n_qpu}\n")
        f.write(f"Entanglement ops: {entanglement_ops}\n")
        f.write(f"measure_qubits: {measure_qubits}\n")
        f.write(
            "# orig_order (q[0]..q[3] -> (qpu_id, ns_pos)): "
            + str(orig_order) + "\n"
        )
        f.write("=" * 60 + "\n\n")
        for i, cmd in enumerate(commands):
            f.write(f"{i}: {cmd}\n")

    print(f"  ✅ Saved {len(commands)} commands → {filepath}")
    print(f"     Entanglement ops : {entanglement_ops}")
    return filename


# ─────────────────────────────────────────────────────────────────────────────
# 4.  MAIN
# ─────────────────────────────────────────────────────────────────────────────

def main():
    # ── Circuit config ────────────────────────────────────────────────────────
    N_QUBITS = 4
    EDGES    = [(0, 1), (1, 2), (2, 3), (3, 0)]   # ring C4
    # Same 4-layer parameters used in the existing 9q QAOA runs
    GAMMAS   = [0.8, 1.2, 1.6, 2.0]
    BETAS    = [0.4, 0.3, 0.2, 0.1]

    print("=" * 60)
    print("4-qubit QAOA  |  Ring C4  |  p=4 layers")
    print("Gammas:", GAMMAS)
    print("Betas :", BETAS)
    print("=" * 60)

    # Build the base QAOA QASM and load into pytket
    qasm_str = generate_qaoa_qasm(N_QUBITS, EDGES, GAMMAS, BETAS)
    base_circ = circuit_from_qasm_str(qasm_str)

    # The data qubits in logical order (q[0]..q[3])
    # circuit_from_qasm_str names them q[0]..q[3]
    from pytket import Qubit
    orig_data_qubits = [Qubit("q", i) for i in range(N_QUBITS)]

    # ── NISQNetworks + seeds tuned to produce exactly N servers ──────────────
    #
    # 1 QPU : 2-server net where server_1 has only 3 slots → too small to hold
    #         any qubit usefully; annealer puts everything on server_0.  seed=3.
    # 2 QPU : standard symmetric 2-server net (13 slots each).  seed=42.
    # 3 QPU : fully-connected 3-server net with 4 slots each; small capacity
    #         forces a 3-way split.  seed=0.
    #
    # These (net, seed) pairs were verified experimentally to produce the
    # correct number of active servers for the 4-qubit ring QAOA circuit.

    CONFIGS = {
        1: dict(
            network=NISQNetwork(
                [[0, 1]],
                {0: list(range(16)), 1: [16, 17, 18]},
            ),
            seed=3,
        ),
        2: dict(
            network=NISQNetwork(
                [[0, 1]],
                {0: list(range(13)), 1: list(range(13, 26))},
            ),
            seed=42,
        ),
        3: dict(
            network=NISQNetwork(
                [[0, 1], [0, 2], [1, 2]],
                {0: list(range(4)), 1: list(range(4, 8)), 2: list(range(8, 12))},
            ),
            seed=0,
        ),
    }

    results_summary = []

    for n_qpu, network in NETWORKS.items():
        print(f"\n── {n_qpu} QPU ──────────────────────────────────────────")

        # Fresh copy + DQCPass each time (DQCPass mutates in-place)
        circ = base_circ.copy()
        DQCPass().apply(circ)

        distribution = PartitioningAnnealing().distribute(circ, network, seed=42)
        assert distribution.is_valid(), "Distribution invalid!"

        dist_circ = distribution.to_pytket_circuit()

        # Derive measure_qubits via the public API
        measure_qubits, orig_order = derive_measure_qubits(
            distribution, orig_data_qubits
        )

        print(f"  Distributed circuit: {dist_circ.n_qubits} qubits")
        print(f"  Qubit mapping  (orig → hw):")
        qm = distribution.get_qubit_mapping()
        for orig_q in orig_data_qubits:
            hw_q = qm[orig_q]
            print(f"    {orig_q}  →  {hw_q.reg_name}[{hw_q.index[0]}]")
        print(f"  measure_qubits : {measure_qubits}")
        print(f"  orig_order     : {orig_order}")

        fname = save_commands(dist_circ, n_qpu, measure_qubits, orig_order, COMMANDS_DIR)
        results_summary.append((n_qpu, measure_qubits, orig_order, fname))

    # ── Summary for parameters.yml ────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("PASTE INTO parameters.yml  (measure_qubits presets):")
    print("=" * 60)
    for n_qpu, mq, orig_order, fname in results_summary:
        mq_str = str(mq).replace(" ", "")
        print(f'  # qaoa 4q {n_qpu}qpu  → commands/{fname}')
        print(f'  # measure_qubits: "{mq_str}"')
        print(f'  # orig_order (q[0..3] positions): {orig_order}')
        print()


if __name__ == "__main__":
    main()
