"""Request-to-ready timing and hierarchical Bell-pair averages."""

from pathlib import Path

import netsquid as ns
import pytest

from qnpack.dqc.protocols.entanglement_timing import EntanglementTimingTracker
from qnpack.dqc.protocols.switch import SwitchedEntanglementWorker
from qnpack.dqc.results import (
    mean_entanglement_fidelity_across_runs,
    mean_entanglement_fidelity_per_run,
    mean_entanglement_time_across_runs,
    mean_entanglement_time_per_run,
    to_dataframe,
)
from qnpack.dqc.sim import DQCSimulation
from qnpack.dqc.simulation import _run_isolated

DQC_DIR = Path(__file__).resolve().parents[1] / 'qnpack' / 'dqc'


def _run_jobs_in_process(jobs, max_workers, total_runs, strip_none=True):
    results = [_run_isolated(j) for j in jobs]
    return [r for r in results if r is not None] if strip_none else results


def test_pair_finishes_when_both_endpoints_are_ready():
    tracker = EntanglementTimingTracker()
    start_ns = ns.SECOND
    tracker.start('pair', {1, 2}, start_ns)
    tracker.endpoint_ready('pair', 1, start_ns + ns.NANOSECOND)
    assert tracker.durations_s == {}
    tracker.endpoint_ready('pair', 2, start_ns + ns.SECOND)
    assert tracker.durations_s['pair'] == pytest.approx(1)


def test_across_runs_uses_per_run_means():
    rows = [
        {
            'run': 0,
            'entanglement_durations': {'a': 1, 'b': 3},
            'entanglement_fidelities': {'a': 1.0, 'b': 0.8},
        },
        {
            'run': 1,
            'entanglement_durations': {'c': 10},
            'entanglement_fidelities': {'c': 0.7},
        },
    ]
    assert mean_entanglement_time_per_run(rows[0]) == pytest.approx(2)
    assert mean_entanglement_time_per_run(rows[1]) == pytest.approx(10)
    assert mean_entanglement_time_across_runs(rows) == pytest.approx(6)
    assert mean_entanglement_fidelity_per_run(rows[0]) == pytest.approx(0.9)
    assert mean_entanglement_fidelity_per_run(rows[1]) == pytest.approx(0.7)
    assert mean_entanglement_fidelity_across_runs(rows) == pytest.approx(0.8)

    entry = {
        'noise_label': 'test', 'col_names': [], 'results': rows,
        'mean_entl_time_s': mean_entanglement_time_across_runs(rows),
        'mean_epr_fidelity': mean_entanglement_fidelity_across_runs(rows),
        'two_q_prob': 0, 'one_q_prob': 0, 'emission_fidelity': 1,
        'collection_efficiency': 1, 'T1': 1, 'T2': 1,
        'one_q_gate_duration': 0, 'two_q_gate_duration': 0,
        'photon_loss': 0, 'init_photon_loss': 0, 'fiber_depolar_rate': 0,
    }
    df = to_dataframe([entry])
    assert df['entl_time_s'].tolist() == pytest.approx([2, 10])
    assert df['mean_entl_time_s'].tolist() == pytest.approx([6, 6])
    assert df['epr_rate_hz'].tolist() == pytest.approx([0.5, 0.1])
    assert df['mean_epr_rate_hz'].tolist() == pytest.approx([1.0 / 6.0, 1.0 / 6.0])
    assert df['epr_fidelity'].tolist() == pytest.approx([0.9, 0.7])
    assert df['mean_epr_fidelity'].tolist() == pytest.approx([0.8, 0.8])


def test_bsm_duration_includes_forced_retry(monkeypatch, tmp_path):
    original_emit = SwitchedEntanglementWorker._emit_photon
    failed_once = set()

    def fail_first_emission(self, position):
        if self.qpu_protocol.qpu_id not in failed_once:
            failed_once.add(self.qpu_protocol.qpu_id)
            return False
        return original_emit(self, position)

    monkeypatch.setattr(
        SwitchedEntanglementWorker, '_emit_photon', fail_first_emission
    )
    monkeypatch.setattr(
        DQCSimulation, '_execute_jobs', staticmethod(_run_jobs_in_process)
    )
    monkeypatch.chdir(tmp_path)
    sim = DQCSimulation(
        parameter_file=str(DQC_DIR / 'parameters.yml'),
        base_dir=str(DQC_DIR), output_dir=str(tmp_path),
    )
    sim.cfg.sim.formalism = 'KET'
    sim.cfg.circuit.mode = 'cisco_v2'
    sim.cfg.circuit.qasm_file = 'qasm/test_magic_v2.qasm'
    sim.cfg.entanglement.method = 'bsm'
    retry_wait_ns = sim.cfg.gate_durations.two_q_gate_duration
    sim.cfg.bsm.retry_duration = retry_wait_ns

    result = sim.start(num_runs=1)[0]
    durations = result['results'][0]['entanglement_durations']
    fidelities = result['results'][0]['entanglement_fidelities']
    assert failed_once == {1, 2}
    assert len(durations) == 2
    assert len(fidelities) == 2
    assert all(0.0 <= f <= 1.0 for f in fidelities.values())
    assert result['mean_epr_fidelity'] == pytest.approx(
        sum(fidelities.values()) / len(fidelities)
    )
    assert max(durations.values()) >= sim.cfg.bsm.detection_window / ns.SECOND


def test_asymmetric_and_double_emission_loss_stay_sub_hundred_us(
    monkeypatch, tmp_path
):
    """Single-sided and double collection losses stay in lockstep at MHz pace."""
    original_emit = SwitchedEntanglementWorker._emit_photon
    call_counts = {1: 0, 2: 0}

    def scripted_emission(self, position):
        qid = self.qpu_protocol.qpu_id
        idx = call_counts[qid]
        call_counts[qid] = idx + 1
        # Attempt 0: QPU 1 loses photon while QPU 2 emits (asymmetric loss).
        if idx == 0 and qid == 1:
            return False
        # Attempt 1: both QPUs lose their photon (double loss -> 500 ns timeout).
        if idx == 1:
            return False
        return original_emit(self, position)

    monkeypatch.setattr(
        SwitchedEntanglementWorker, '_emit_photon', scripted_emission
    )
    monkeypatch.setattr(
        DQCSimulation, '_execute_jobs', staticmethod(_run_jobs_in_process)
    )
    monkeypatch.chdir(tmp_path)
    sim = DQCSimulation(
        parameter_file=str(DQC_DIR / 'parameters.yml'),
        base_dir=str(DQC_DIR), output_dir=str(tmp_path),
    )
    sim.cfg.sim.formalism = 'KET'
    sim.cfg.circuit.mode = 'cisco_v2'
    sim.cfg.circuit.qasm_file = 'qasm/test_magic_v2.qasm'
    sim.cfg.entanglement.method = 'bsm'
    sim.cfg.qpu.collection_efficiency = 1.0
    sim.cfg.bsm.coupling_efficiency = 1.0

    result = sim.start(num_runs=1)[0]
    durations = result['results'][0]['entanglement_durations']
    assert call_counts[1] >= 4 and call_counts[2] >= 4
    assert len(durations) == 2
    # Both Bell pairs must finish in tens of microseconds (never multi-ms).
    assert max(durations.values()) < 100e-6


@pytest.mark.parametrize(
    'simulated_length_km, q_lightspeed, c_lightspeed, expected_q_delay_ns, expected_c_delay_ns',
    [
        (0.01, 200_000.0, 200_000.0, 50.0, 50.0),
        (1.0, 200_000.0, 200_000.0, 5_000.0, 5_000.0),
        (10.0, 200_000.0, 100_000.0, 50_000.0, 100_000.0),
    ],
)
def test_channel_delays_use_km_units_in_direct_and_switched_modes(
    simulated_length_km,
    q_lightspeed,
    c_lightspeed,
    expected_q_delay_ns,
    expected_c_delay_ns,
):
    """Quantum and classical FibreDelayModel channels compute delay in ns from km and km/s."""
    from copy import deepcopy
    from netsquid.components.cchannel import ClassicalChannel
    from netsquid.components.models.delaymodels import FibreDelayModel
    from netsquid.components.qchannel import QuantumChannel
    from qnpack.common.config import Config
    from qnpack.dqc.network import build_network, load_topology

    cfg = Config(str(DQC_DIR / 'parameters.yml'))
    cfg.channel.simulated_length_km = simulated_length_km
    cfg.channel.q_lightspeed = q_lightspeed
    cfg.channel.c_lightspeed = c_lightspeed
    cfg.switch.internal_length_km = simulated_length_km

    switched_topo = load_topology(str(DQC_DIR / 'topology' / 'topology_v2.json'))
    # Build a single-BSM topology for direct mode by keeping only the first BSM node
    direct_topo = deepcopy(switched_topo)
    bsm_seen = 0
    filtered_nodes = []
    for node_entry in direct_topo[0]['nodes']:
        if node_entry.get('systemSettings', {}).get('type') == 'BSMNode':
            bsm_seen += 1
            if bsm_seen > 1:
                continue
        filtered_nodes.append(node_entry)
    direct_topo[0]['nodes'] = filtered_nodes

    for mode_name, topo in (('switched', switched_topo), ('direct', direct_topo)):
        net, *_ = build_network(cfg, topo)
        fibre_q_channels = 0
        fibre_c_channels = 0
        for conn in net.connections.values():
            for attr in ('channel_AtoB', 'channel_BtoA'):
                ch = getattr(conn, attr, None)
                if ch is None:
                    continue
                assert ch.properties['length'] == pytest.approx(simulated_length_km)
                dm = ch.models.get('delay_model')
                if not isinstance(dm, FibreDelayModel):
                    continue
                delay_ns = ch.compute_delay()
                if isinstance(ch, QuantumChannel):
                    fibre_q_channels += 1
                    assert dm.c == pytest.approx(q_lightspeed)
                    assert delay_ns == pytest.approx(expected_q_delay_ns)
                elif isinstance(ch, ClassicalChannel):
                    fibre_c_channels += 1
                    assert dm.c == pytest.approx(c_lightspeed)
                    assert delay_ns == pytest.approx(expected_c_delay_ns)

        assert fibre_q_channels > 0, f"No quantum fibre channels found in {mode_name} mode"
        assert fibre_c_channels > 0, f"No classical fibre channels found in {mode_name} mode"

        if mode_name == 'switched' and net.q_switch is not None:
            for int_ch in net.q_switch.internal_channels.values():
                assert int_ch.properties['length'] == pytest.approx(simulated_length_km)
                assert int_ch.compute_delay() == pytest.approx(expected_q_delay_ns)

