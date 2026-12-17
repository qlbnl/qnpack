# DQC Simulator Architecture

A NetSquid-based simulator for **distributed quantum computing**: a circuit
too large for one QPU is partitioned across several, and the pieces are
stitched back together with entanglement.

This document covers how the simulator is structured and how it supplies
entanglement — either via an idealized magic distributor or via heralded
BSM rounds (on-demand, pooled with fallback, or pool-only).

---

## 1. The problem

A remote two-qubit gate cannot be executed directly. The standard
construction (eJPP — embedded justified Pauli propagation) instead:

1. establishes a Bell pair between a **communication qubit** on each QPU,
2. uses it to teleport control onto the remote QPU,
3. runs the gate locally,
4. releases the communication qubit.

Every remote gate therefore pays for a Bell pair, and Bell pairs are slow:
generation is probabilistic, so a pair costs a detection window multiplied
by the expected number of retries. On the bundled circuits this dominates
everything else — `grover_9_3qpu` performs 5408 entanglement operations.

The simulator's central concern is **where that latency goes**.

---

## 2. Physical model

### Nodes

| Node | Role |
|---|---|
| **QPU** | Holds qubits and executes gates. Memory is split into a *communication* region (positions 0–19, used for entanglement) and a *data* region (20+, holding circuit state). |
| **BSM** | Bell-state measurement detector. Two QPUs each emit a photon; the BSM interferes them and heralds success or failure. One physical detector, one gated window. |
| **Controller** | Global coordinator. Parses the circuit, assigns work, and runs the barrier that keeps QPUs in lock-step. |
| **Switch** | Optional. With more than one BSM, an optical switch plus a classical switch route QPU↔BSM traffic instead of direct fibre. |

### Topology is authoritative

Qubit counts and connectivity come from the topology JSON, never from
[`parameters.yml`](parameters.yml). Code that allocates qubits must respect
the topology's declared capacity — a QPU declaring 2 communication qubits
must never be handed position 19.

The topology file path and every tunable network or protocol value are
declared in [`parameters.yml`](parameters.yml). This includes BSM detector
settings and clock rate, lengths used when topology data omits a channel
length, simulated channel length, optical switch settings, and EPR factory
maintenance limits. A missing required setting stops the run instead of
selecting a value in Python code. Circuit gate angles and fixed Bell-state
algebra are defined by the circuit and protocol, respectively.

### Entanglement, physically

```mermaid
sequenceDiagram
    participant A as QPU A
    participant BSM
    participant B as QPU B
    Note over A,B: both prepare a comm qubit and emit a photon
    A->>BSM: photon
    B->>BSM: photon
    Note over BSM: gated detection window
    BSM->>A: herald (success / failure)
    BSM->>B: herald (success / failure)
    Note over A,B: on success, one side applies a Pauli correction
```

Failure is normal and the round simply repeats. Because the BSM has **one
detector and one gated window**, two entanglement rounds overlapping on the
same BSM would make the herald unattributable — which is why BSM access is
leased (§4.3).

---

## 3. Code layout

```
sim.py                     CLI entry point (dqc-sim)
simulation.py              DQCSimulation — the run loop and worker pool
config.py                  explicit config validation, measure-qubit resolution, noise sweeps
results.py                 bitstrings, CSV, plots, timing/rate/fidelity summaries
network/
  topology.py              read topology; create QPU / BSM / controller nodes
  channels.py              wire each plane: control, classical, quantum, BSM, factory
  builder.py               assemble; choose switched vs direct mode
protocols/
  core.py                  DQCProtocol — owns every sub-protocol, handles teardown
  controller.py            ControllerProtocol — scheduling, barriers, pool management
  qpu.py                   QPUProtocol — gate execution, eJPP, entanglement workers
  bsm.py                   BSMProtocol — detection loop, plane selection
  epr_factory.py           EPRFactoryProtocol + FactoryEntanglementWorker
  epr_pool.py              EPRPairPool — bounded store of pre-generated pairs
  epr_params.py            analytical magic-state delay from physical loss parameters
  entanglement_timing.py   EntanglementTimingTracker — per-pair latency and fidelity
  fidelity.py              FidelityTracker — T1/T2 decay model
  switch.py                switched-mode entanglement worker
frontends/                 circuit input: tket command files, QASM 3 (cisco / cisco_v2)
models/                    node construction, switches, instruction set, validation
labeling/                  assigns process labels used for barrier synchronisation
```

### Protocols

Every protocol is a NetSquid `NodeProtocol` — a generator that yields on
event expressions. They communicate only through ports and signals.

| Protocol | Runs on | Responsibility |
|---|---|---|
| [`DQCProtocol`](protocols/core.py) | — | Owns every sub-protocol; starts them, waits for the active QPUs, tears down |
| [`ControllerProtocol`](protocols/controller.py) | Controller | Parses and labels the circuit, dispatches commands, runs barriers, drives pre-fill and refill, chooses pool slots |
| [`QPUProtocol`](protocols/qpu.py) | QPU | Executes gates, handles eJPP, votes at barriers, consumes pooled pairs, owns per-BSM entanglement workers |
| [`BSMProtocol`](protocols/bsm.py) | BSM | Detection loop; selects circuit or factory plane by message type |
| [`EPRFactoryProtocol`](protocols/epr_factory.py) | QPU | Owns per-peer pools; freshness sweep |
| `FactoryEntanglementWorker` | QPU | Emit-detect-retry on the factory plane. **One per node**, not per BSM — switched mode multiplexes every BSM onto one factory port, so concurrent workers would steal each other's messages |

### Execution flow

```mermaid
flowchart LR
    F[frontend<br/>parse circuit] --> L[labeling<br/>process maps]
    L --> C[controller<br/>schedule]
    C --> Q[QPUs<br/>execute]
    Q --> R[results<br/>bitstrings, CSV]
```

The controller parses and labels the circuit, then dispatches commands per
timeslot. QPUs run their command lists, synchronising at each remote
operation through a **barrier**: both parties report ready, and only then
does the controller issue the clock tick that starts the operation.

### Frontend differences

| | `tket` | `cisco` / `cisco_v2` (QASM 3) |
|---|---|---|
| source | `commands/*.txt` | `qasm/*.qasm` |
| remote gate | `ejpp_start` / `ejpp_end` op pairs | `entanglement_gen` + `measure` + `if_gate` |
| comm qubit released by | `ejpp_start` (data side), `ejpp_end_link` (link side) | `measure` |

Unlike `tket`, the QASM 3 frontends emit no `ejpp_*` operations. Communication
qubit remapping and release state must therefore handle both the `ejpp_*`
lifecycle and the QASM 3 `measure` lifecycle — see §6.

---

## 4. Entanglement modes

`entanglement.method` selects `magic` or `bsm`. In `magic` mode, a
`PerfectStateMagicDistributor` delivers a perfect Φ⁺ pair directly into the
chosen communication positions on the two QPUs. The controller waits for both
halves to arrive before releasing the barrier. The delivery delay is the
explicit `entanglement.magic_state_delay_ns` value (set to zero for instant
generation, or derived analytically from loss parameters via
[`magic_delay_from_losses`](protocols/epr_params.py)). This bypasses photon
loss, the detector, retries, and generation noise; memory and gate noise after
delivery still follow their own settings.

`bsm` runs the physical photon-emission, detector, retry, and pool paths
described below. The EPR factory requires `entanglement.method: bsm`.

### Entanglement timing, rate, and fidelity

For each `entanglement_gen` label, [`EntanglementTimingTracker`](protocols/entanglement_timing.py)
starts its timer when the controller receives both QPUs' ready messages. In
BSM mode it stops after both memory halves are ready, including detector clock
waits, retries, herald travel, and required Pauli corrections. In magic mode
it stops when the distributor has installed both halves (zero simulated time
when `magic_state_delay_ns: 0`). For pooled BSM pairs, the timer measures the
time from the paired request to both QPUs consuming their pre-generated
halves. Once both halves are ready, the tracker also non-destructively
evaluates the Bell-state fidelity `⟨Φ⁺|ρ|Φ⁺⟩`.

Each run records its mean per-pair entanglement latency (`entl_time_s`), rate
(`epr_rate_hz`), and Bell-state fidelity (`epr_fidelity`), while
`mean_entl_time_s`, `mean_epr_rate_hz`, and `mean_epr_fidelity` aggregate the
equal-weight per-run means across runs. All fields are written to the result
CSV (whose filename includes the entanglement method so BSM and magic outputs
can coexist) and logged in the run summary.

Within `bsm`, three factory settings selected by [`parameters.yml`](parameters.yml)
share the same detector machinery and differ in *when* pairs are generated.

| Mode | `enabled` | `pool_only` | Pairs generated |
|---|---|---|---|
| **On-demand** | `false` | — | When the circuit asks, blocking |
| **Pooled with fallback** | `true` | `false` | Ahead of time + refilled; falls back on-demand |
| **Pool-only** | `true` | `true` | Ahead of time + refilled; waits instead of falling back |

What happens when a QPU reaches an `entanglement_gen` command:

```mermaid
flowchart TD
    E[entanglement_gen reached] --> V{factory enabled?}
    V -- no --> OD[BSM round, blocking]
    V -- yes --> P{usable pair<br/>in pool?}
    P -- yes --> CS[consume the slot<br/>the controller named]
    P -- no --> PO{pool_only?}
    PO -- no --> OD
    PO -- yes --> W[wait for refill<br/>up to drain_timeout_ns]
    W --> A{pair arrived?}
    A -- yes --> CS
    A -- no --> WARN[warn, degrade to on-demand]
    WARN --> OD
```

Consumption still goes **through the barrier**: a pooled pair must be taken
on both sides or neither, so both QPUs vote and the controller only sets
`use_pool` on a unanimous vote. This keeps execution in lock-step and leaves
the on-demand path byte-identical when the factory is off.

### 4.1 On-demand — the baseline

The QPU reaches an `entanglement_gen` command, votes ready, and blocks while
the controller drives a BSM round. Simple and always correct, but every
remote operation pays full entanglement latency on the critical path.

This mode is the **correctness reference**: the other two are validated by
comparing their output distributions against it.

### 4.2 Pooled — the EPR factory

The factory pre-generates Bell pairs into per-pairing pools and refills them
during execution, so a remote operation can consume a pair that already
exists.

```mermaid
flowchart TD
    Ctrl[Controller] -->|arms both endpoints| FA[EPRFactory A]
    Ctrl -->|arms both endpoints| FB[EPRFactory B]
    Ctrl -->|factory_start_entanglement| BSM
    FA -->|owns| WA[FactoryWorker A]
    FB -->|owns| WB[FactoryWorker B]
    WA -->|emits on factory plane| BSM
    WB -->|emits on factory plane| BSM
    BSM -->|factory clk + herald| WA
    BSM -->|factory clk + herald| WB
    WA -->|record_pair| PA[EPRPairPool A]
    WB -->|record_pair| PB[EPRPairPool B]
    QA[QPU A] -->|consume_slot| PA
    QB[QPU B] -->|consume_slot| PB
```

Four design elements make this work.

#### A dedicated classical plane

The factory cannot share the circuit's NetSquid ports. If both await
`clk_from_{bsm}` and `bsm_res_from_{bsm}`, NetSquid delivers each message to
whichever waiter the scheduler picks; the two protocols steal each other's
clock ticks and heralds, and the simulation deadlocks. This is structural —
no amount of ordering avoids it.

The factory therefore has parallel, disjoint ports:

| Plane | QPU ports (direct) | BSM ports |
|---|---|---|
| Circuit | `clk_from_{bsm}`, `bsm_res_from_{bsm}` | `clk_to_{side}`, `BSM_res_to_{side}` |
| Factory | `factory_clk_from_{bsm}`, `factory_bsm_res_from_{bsm}` | `factory_clk_to_{side}`, `factory_BSM_res_to_{side}` |

[`BSMProtocol`](protocols/bsm.py) picks the plane from the message type:
`start_entanglement` → circuit, `factory_start_entanglement` → factory. The
detection loop is identical either way. In switched mode the
`ClassicalSwitch` carries mirrored factory ports.

#### Storage disjoint from compiler positions

The compiler names specific comm positions and **recycles** them: position 0
serves peer A early and peer B later. That is harmless during execution — a
qubit holds one pair at a time — but pools are filled *in advance*, so both
pairings would stage a pair on the same qubit and the second would destroy
the first.

So pool storage is allocated independently, from the top of the comm region
downward, disjoint from every position the circuit names. A
`{compiler_position: actual_position}` remap table then redirects each
reference, installed at consumption and dropped at release.

> **Every comm-qubit use site must resolve through this table** — gates,
> corrections, measurement, and release alike. Missing one is not a crash
> but a wrong answer: the operation silently addresses an untouched qubit.

#### Slot identity, chosen by the controller

Consuming a Bell pair is two-sided: if QPU 1 takes the half on its qubit 19,
QPU 2 must take the matching half on its qubit 16, or both are operating on
qubits entangled with something else.

Each pair carries a **`slot_id`** written into both halves at generation.
The **controller names the slot** in the clock tick, choosing from the
intersection of both sides' usable sets, and both endpoints call
`consume_slot`. Independent lowest-slot selection by each endpoint would only
agree while a pool is static; under continuous refill, endpoints consume at
slightly different instants, so a newly committed slot could otherwise be
visible to one side and not the other.

Slot agreement is verified at runtime: the first QPU to reach a label
publishes what it took and the second verifies identical `slot_id` and
crossed positions, logging `POOL DESYNC` on mismatch.
[`test_slot_agreement.py`](../../tests/test_slot_agreement.py) exercises
mismatched consumption directly to confirm that the detector triggers.

#### Fidelity-aware eviction

Stored pairs decohere. For a |Φ⁺⟩ pair in two independent T1/T2 memories:

```
F(t) = ¼ (1 + e^(−t/T1ᴬ) e^(−t/T1ᴮ) + 2 e^(−t/T2ᴬ) e^(−t/T2ᴮ))
```

[`FidelityTracker`](protocols/fidelity.py) inverts this to a maximum useful
age, and a periodic sweep discards pairs past it. With the default
`T1=T2=1e15` decoherence is negligible; with realistic trapped-ion values
(`T1=600 ms`, `T2=60 ms`) a 30 ms-old pair has already fallen to F≈0.68.

### 4.3 Continuous refill

Pre-fill alone cannot keep up: a pool of a few dozen pairs against thousands
of operations leaves most of the circuit on the on-demand path. Refill
regenerates slots *during* execution.

Three constraints shape it.

**BSM leasing.** One round per BSM at a time, or heralds become
unattributable. Refill and the circuit lease from the same arbiter, so they
can never fire on one BSM simultaneously.

**Non-blocking dispatch.** The controller must keep draining `start_ready`
messages while refill is in flight; if it blocks, the circuit stalls behind
its own entanglement supply.

**Commit protocol.** A refilled pair is invisible until *both* halves land.
A half-landed slot offered to one endpoint is a desync waiting to happen.

Two additional operational requirements:

- **Memory busy-ness is per position, not per processor.**
  `mem_positions[i].busy` is what matters; the processor-wide `qmemory.busy`
  is not. Refilling a comm qubit genuinely proceeds in parallel with data
  qubit gates. Guarding on the processor-wide flag deadlocks.
- **Refill must stop for finished QPUs**, checked per pairing. A round
  dispatched after a QPU is done retries forever and `sim_run()` never
  returns. Halting globally on the first `done` is also wrong: it starves
  pairings whose QPUs are still running.

### 4.4 Pool-only and block-on-drain

With `pool_only: true` there is no on-demand fallback — a QPU whose pool is
empty waits on the factory's `PAIR_GENERATED` signal.

The wait is **bounded** by `drain_timeout_ns`. On timeout the QPU **degrades
to on-demand with a warning** rather than aborting: a transient shortfall
should not discard an otherwise valid run, but it should be visible. Two
exhaustion modes are reported distinctly:

| Warning | Meaning |
|---|---|
| `POOL STARVATION TIMEOUT` | Refill *can* progress; it was simply too slow |
| `POOL TOO SHALLOW` | Every slot is pinned; no refill is possible, waiting cannot help |

Both are real signals — demand exceeded regeneration throughput, so either
the pool is too shallow or the BSMs are saturated.

---

## 5. Configuration

```yaml
epr_factory:
  enabled: false              # false → on-demand only
  pool_size_per_pair: 8       # demand the pool absorbs before waiting on refill
  comm_qubits_reserved: 16    # max comm qubits per QPU for pool storage
  min_fidelity: 0.9           # staleness threshold
  check_interval_ns: 1000000  # freshness sweep period
  max_maintain_rounds: 100000 # maximum factory maintenance sweeps per run
  pool_only: true             # no on-demand fallback; wait for refill
  drain_timeout_ns: 5000000   # bound on that wait
```

Pool storage competes with the circuit for the same comm qubits, so
`comm_qubits_reserved` is clamped to what the topology actually provides
minus what the circuit uses, and split **evenly across each QPU's peers**.
Because usable pre-fill capacity for any QPU pairing is bounded by `min()` of
the two endpoints' allocations, even splitting prevents earlier peers from
starving secondary pairings and ensures aggregate pool coverage scales
monotonically with `pool_size_per_pair`.

If the circuit already uses every comm qubit, that QPU's pools are dropped
with a warning and its entanglement is served on demand.

---

## 6. Protocol and state invariants

**Resolve comm positions through the remap table at every use site.**
Gates, Pauli corrections, measurement, and release must all resolve through
the remap table. Because a pooled pair resides in reserved pool storage rather
than the compiler-nominated position, bypassing the remap table on any path
addresses an unentangled qubit and leaks the pooled slot.

**Update release state on every release path.**
QASM 3 frontends (`cisco` / `cisco_v2`) release communication qubits via
`measure`, whereas `tket` releases via `ejpp_start` and `ejpp_end_link`.
Remap cleanup and pool slot release must run on both paths.

**Do not rebind a remap entry that is still live.** The data side resolves
`free_comm_qubit` through the table, so rebinding an active key would cause
the earlier operation to free the wrong qubit and leak the original slot.

**`ejpp_end` releases nothing locally.** Its `comm_qubit` names the *remote*
position. Only `ejpp_start` (data side) and `ejpp_end_link` (link side)
release locally.

**Do not await idle QPUs.** A circuit need not use every QPU declared by the
topology (for example, a 2-QPU circuit mapped onto a 3-QPU topology). An idle
QPU never signals `SUCCESS`; if awaited, active factory maintenance loops
would keep the NetSquid event queue alive indefinitely. `DQCProtocol` derives
the active QPU set from the parsed commands and stops unused sub-protocols.

**Halt protocol clocks on teardown.** `BSMProtocol` and `ControllerProtocol`
drive NetSquid `Clock` components configured with `max_ticks=-1`. Both
override `stop()` and `reset()` to stop their clocks whenever the protocol
halts so that no orphaned tick events keep `ns.sim_run()` alive across runs.

**Validate pooled execution by full distribution (TVD), not modal bitstring.**
On nearly uniform or noisy distributions, the modal bitstring can vary from
run to run and is not a reliable correctness discriminator. End-to-end tests
compare total variation distance (TVD) against two independent baseline runs,
using the baseline-vs-baseline TVD to establish the sampling noise floor.

---

## 7. Tests

| Test | Scope |
|---|---|
| [`test_dqc_explicit_config.py`](../../tests/test_dqc_explicit_config.py) | Required configuration enforcement via `require_cfg` |
| [`test_clock_teardown.py`](../../tests/test_clock_teardown.py) | BSM/controller clock teardown and multi-run termination |
| [`test_magic_entanglement.py`](../../tests/test_magic_entanglement.py) | `magic` distributor Φ⁺ delivery across `KET`/`STAB` and all frontends |
| [`test_entanglement_timing.py`](../../tests/test_entanglement_timing.py) | Pair latency/fidelity tracking, loss-retry lockstep, and `km`/`km/s` fiber delay models |
| [`test_fidelity.py`](../../tests/test_fidelity.py) | T1/T2 decay and staleness threshold calculations |
| [`test_epr_pool.py`](../../tests/test_epr_pool.py) | Pool insertion, slot-ordered consumption, and eviction |
| [`test_refill_scheduler.py`](../../tests/test_refill_scheduler.py) | BSM leasing: one round per BSM, conflict serialisation, disjoint pairing batches |
| [`test_epr_factory_integration.py`](../../tests/test_epr_factory_integration.py) | Factory configuration wiring and baseline-vs-factory simulation integration |
| [`test_prefill_smoke.py`](../../tests/test_prefill_smoke.py) | Port wiring, pre-fill, and pool consumption smoke check |
| [`test_slot_agreement.py`](../../tests/test_slot_agreement.py) | Endpoint slot agreement and desync detector verification |
| [`test_comm_qubit_constraints.py`](../../tests/test_comm_qubit_constraints.py) | Pool storage clamping against topology communication-qubit capacity |
| [`test_pool_tvd.py`](../../tests/test_pool_tvd.py) | **`tket` output distribution matches baseline by TVD** |
| [`test_cisco_factory.py`](../../tests/test_cisco_factory.py) | **`cisco` terminates with idle QPUs and matches baseline by TVD** |
| [`test_e2e_factory.py`](../../tests/test_e2e_factory.py) | End-to-end baseline-vs-factory comparison |

The TVD tests verify statistical equivalence between pooled and on-demand
execution. End-to-end tests are watchdog-guarded so any deadlock fails
deterministically instead of hanging.

---

## 8. Known limitations

- **Multi-BSM throughput is unverified end to end.** Leasing rules are
  covered by unit tests, while the bundled topologies wire one BSM per
  pairing. Exercising multi-BSM parallelism end to end requires a topology
  with redundant BSMs per QPU pair.
- **One live pooled pair per compiler position.** The remap table is keyed
  by compiler position, so a second concurrent pair nominating an active key
  falls back to on-demand for that operation. eJPP episodes on a given
  position are sequential, so this rarely binds, though it bounds concurrent
  drain depth.
- **Fidelity vs availability under high decoherence.** Under very short T1/T2
  coherence times relative to circuit duration, pairs refilled early can
  expire before consumption and trigger repeated regeneration.
- **Latency benchmarking.** Pre-fill shifts entanglement generation cost ahead
  of circuit execution rather than eliminating total BSM work; quantifying
  wall-clock circuit latency savings requires workloads whose critical path
  is dominated by hideable entanglement latency.
- **Single-use Bell pairs.** Consuming a Bell pair measures it; gate
  aggregation onto a single distributed pair happens upstream in the compiler
  (for example, `pytket-dqc` eJPP grouping).
- **Environment.** NetSquid 1.1.8's compiled Cython extensions require
  `numpy<2`.
