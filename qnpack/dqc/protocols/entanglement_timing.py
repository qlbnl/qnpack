"""Timing and fidelity from a paired entanglement request to an available Bell pair."""

import netsquid as ns
from netsquid.qubits import ketstates as ks
from netsquid.qubits import qubitapi as qapi


def measure_bell_fidelity(qubits):
    """Non-destructively compute ``<Phi+|rho|Phi+>`` for a 2-qubit pair."""
    if qubits is None or len(qubits) != 2:
        return None
    q0, q1 = qubits
    if q0 is None or q1 is None or q0.qstate is None or q1.qstate is None:
        return None
    return float(qapi.fidelity([q0, q1], ks.b00, squared=True))


class EntanglementTimingTracker:
    """Record duration and fidelity per remote Bell pair once both halves are ready."""

    def __init__(self):
        self.started_ns = {}
        self.participants = {}
        self.ready_ns = {}
        self.qubits = {}
        self.durations_s = {}
        self.fidelities = {}

    def start(self, label, qpu_ids, time_ns):
        if label in self.started_ns:
            raise RuntimeError(f'Duplicate entanglement request {label!r}')
        self.started_ns[label] = time_ns
        self.participants[label] = frozenset(qpu_ids)
        self.ready_ns[label] = {}
        self.qubits[label] = {}

    def endpoint_ready(self, label, qpu_id, time_ns, qubit=None):
        """Finish when the last endpoint has its corrected Bell-pair half."""
        if label not in self.started_ns:
            raise RuntimeError(f'Unknown entanglement request {label!r}')
        if qpu_id not in self.participants[label]:
            raise RuntimeError(f'Unexpected QPU {qpu_id} for {label!r}')
        ready = self.ready_ns[label]
        if qpu_id in ready:
            raise RuntimeError(f'QPU {qpu_id} reported {label!r} twice')
        ready[qpu_id] = time_ns
        if qubit is not None:
            self.qubits[label][qpu_id] = qubit
        if ready.keys() == self.participants[label]:
            ordered_qids = sorted(self.participants[label])
            pair_qubits = [
                self.qubits[label].get(qid) for qid in ordered_qids
            ]
            fidelity = (
                measure_bell_fidelity(pair_qubits)
                if all(q is not None for q in pair_qubits)
                else None
            )
            self._finish(label, max(ready.values()), fidelity=fidelity)

    def magic_ready(self, label, time_ns, qubits=None):
        """The distributor has placed both perfect halves in QPU memories."""
        if label not in self.started_ns:
            raise RuntimeError(f'Unknown entanglement request {label!r}')
        fidelity = measure_bell_fidelity(qubits) if qubits is not None else 1.0
        self._finish(label, time_ns, fidelity=fidelity)

    def request_time_ns(self, label):
        return self.started_ns[label]

    def _finish(self, label, time_ns, fidelity=None):
        if label in self.durations_s:
            raise RuntimeError(f'Entanglement request {label!r} completed twice')
        duration_ns = time_ns - self.started_ns[label]
        if duration_ns < 0:
            raise RuntimeError(f'Negative entanglement duration for {label!r}')
        self.durations_s[label] = duration_ns / ns.SECOND
        if fidelity is not None:
            self.fidelities[label] = fidelity
