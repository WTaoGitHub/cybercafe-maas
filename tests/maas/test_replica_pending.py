import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_replica_writer_v2 as fixture
from test_replica_contract import config
from test_replica_reconcile import worker
from test_replica_reconcile import model
from maas_platform.replica_contract import ControlPolicy
from maas_platform.replica_pending import PendingControl
from maas_platform.replica_native_proof import SOURCES, SOURCES_BY_VERSION
from maas_replica_apply import ManagementConnectUnavailable


class PendingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f = fixture.WriterV2Test(methodName='runTest'); self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.rows['models'][1]['placement_strategy'] = 'spread'
        self.f.set_running(3, ready=1)
        for row in self.f.rows['model-instances'].values():
            if row['state'] == 'pending':
                row['state_message'] = 'No suitable workers.\nDetails:\nInsufficient resources'
        self.proof = self.f.root/'proof.json'
        self.proof.write_text(json.dumps({'version': 'v2.2.3', 'source_sha256': SOURCES,
                                         'endpoint_sha256': hashlib.sha256(b'').hexdigest(),
                                         'scores': {'status': 100, 'offload': 10, 'placement': 1}}))
        self.proof.chmod(0o600); self.f.writer.native_proof = self.proof

    async def observe_for(self, seconds):
        result = await self.f.advance()
        while seconds:
            step = min(10, seconds); self.f.now += step; seconds -= step
            result = await self.f.advance()
        return result

    async def test_fixed_gpu_cancels_pending_observation_and_unpinning_restarts_it(self):
        self.assertEqual(await self.observe_for(179), 'pending_observation')
        row = self.f.rows['models'][1]
        row['gpu_selector'] = {'gpu_ids': ['old:cuda:0'], 'gpus_per_replica': 1}
        self.assertEqual(await self.observe_for(190), 'idle')
        self.assertEqual(self.f.observer.view['plan']['pending_control'][1]['state'], 'unsupported_placement')
        self.assertEqual(self.f.observer.pending_control.read()['models'], {})
        row['gpu_selector'] = {'gpu_ids': [], 'gpus_per_replica': 1}
        self.assertEqual(await self.observe_for(179), 'pending_observation')
        self.assertEqual(self.f.writes, [])
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual([r['replicas'] for r in self.f.writes], [2])

    async def test_startup_headroom_alone_never_qualifies_existing_pending_for_contraction(self):
        # One Pending PP fits the native budget, while a new MaaS request would not.
        claim = 3584 << 20
        self.f.rows['models'][1]['env']['GPUSTACK_MODEL_VRAM_CLAIM'] = str(claim)
        self.f.set_running(2, ready=1)
        self.f.rows['model-instances'][2]['state_message'] = 'No suitable workers.'
        card = self.f.rows['workers'][4]
        card['system_reserved']['vram'] = 0
        card['status']['gpu_devices'][0]['memory'].update(total=16376 << 20, allocated=12 << 30)
        await self.observe_for(190)
        plan = self.f.observer.view['plan']
        self.assertLess(plan['startup_vram']['free_after_reserve_bytes'], claim)
        self.assertEqual(plan['pending_control'][1]['state'], 'pending_not_confirmed_resource_shortage')
        self.assertEqual(self.f.writes, [])

    async def test_179_no_write_180_contracts_then_finishes_without_new_three_minutes(self):
        self.assertEqual(await self.observe_for(179), 'pending_observation')
        self.assertEqual(self.f.writes, [])
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual([x['replicas'] for x in self.f.writes], [2, 1])
        self.assertEqual(self.f.rows['model-instances'][1]['state'], 'running')
        for _ in range(3):
            self.f.now += 10
            self.assertEqual(await self.f.advance(), 'pending_hold')
        self.assertEqual(len(self.f.writes), 2)

    async def test_missing_native_proof_keeps_unique_healthy_instance_protected(self):
        self.f.writer.native_proof = None
        self.assertEqual(await self.observe_for(180), 'native_scale_down_proof_required')
        self.assertEqual(self.f.writes, [])

    async def test_231_pending_requires_matching_version_and_reviewed_scorers(self):
        fixture.use_231(self.f)
        self.assertEqual(await self.observe_for(180), 'native_scale_down_proof_required')
        proof = json.loads(self.proof.read_text())
        proof['version'] = 'v2.3.1'
        self.proof.write_text(json.dumps(proof))
        self.assertEqual(await self.f.advance(), 'native_scale_down_proof_required')
        self.assertEqual(self.f.writes, [])
        proof['source_sha256'] = SOURCES_BY_VERSION['v2.3.1']
        self.proof.write_text(json.dumps(proof))
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual(self.f.rows['model-instances'][1]['state'], 'running')

    def set_unreachable_pending(self, ident):
        self.f.rows['workers'][42] = {**worker(42), 'state': 'unreachable', 'unreachable': True}
        self.f.rows['model-instances'][ident].update(
            worker_id=42, gpu_indexes=[0], computed_resource_claim={'vram': {'0': 4}})

    async def test_bound_resource_pending_contracts_fourteen_to_three_then_can_grow(self):
        raw = config(mode='apply')
        raw['models']['1']['max_replicas'] = 32
        raw['reconcile']['stability_s'] = 0
        self.f.policy = self.f.refresh_value = ControlPolicy(raw, allow_apply=True)
        self.f.writer.model_caps = {1: 32}
        self.f.set_running(14, ready=3)
        self.f.rows['workers'][4]['status']['gpu_devices'][0]['memory']['total'] = (1 << 30) + 12
        rows = self.f.rows['model-instances']
        for row in rows.values():
            if row['state'] == 'pending':
                row['state_message'] = 'No suitable workers.'
        self.set_unreachable_pending(4)
        self.assertEqual(await self.observe_for(179), 'pending_observation')
        self.assertEqual(self.f.writes, [])
        for desired in range(13, 2, -1):
            self.f.now += 1
            self.assertEqual(await self.f.advance(), 'confirmed')
            self.assertEqual(self.f.writes[-1]['replicas'], desired)
            self.assertEqual({i for i, r in rows.items() if r['state'] == 'running'}, {1, 2, 3})
        self.assertEqual(await self.f.advance(), 'pending_hold')
        self.f.rows['workers'][5] = worker(5)
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual(self.f.writes[-1]['replicas'], 4)

    async def test_worker_not_ready_and_unreachable_share_capacity_and_observation(self):
        self.set_unreachable_pending(2)
        self.f.rows['workers'][42].update(state='not_ready', unreachable=False)
        self.assertEqual(await self.observe_for(90), 'pending_observation')
        first = self.f.observer.view['plan']
        self.f.rows['workers'][42].update(state='unreachable', unreachable=True)
        self.assertEqual(await self.observe_for(89), 'pending_observation')
        second = self.f.observer.view['plan']
        self.assertEqual(first['capacity_target'], second['capacity_target'])
        self.assertEqual(first['pending_control'][1]['target'], second['pending_control'][1]['target'])
        self.f.rows['workers'][42].update(state='not_ready', unreachable=True)
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual(set(self.f.rows['model-instances']), {1})

    async def test_bound_pending_requires_strict_score_gap_and_unreachable_worker(self):
        self.set_unreachable_pending(2)
        proof = json.loads(self.proof.read_text())
        proof['scores']['status'] = 22  # Half-status plus the other scorers can tie a healthy instance.
        self.proof.write_text(json.dumps(proof))
        self.assertEqual(await self.observe_for(180), 'native_scale_down_proof_required')
        self.f.rows['workers'][42] = worker(42)
        self.f.now += 1
        await self.f.advance()
        self.assertEqual(self.f.observer.view['plan']['pending_control'][1]['state'],
                         'pending_not_confirmed_resource_shortage')
        self.assertEqual(self.f.writes, [])

    def set_mixed_cohort(self, *, ready, desired, state):
        raw = config(mode='apply')
        raw['models']['1']['max_replicas'] = 32
        raw['reconcile']['stability_s'] = 0
        self.f.policy = self.f.refresh_value = ControlPolicy(raw, allow_apply=True)
        self.f.writer.model_caps = {1: 32}
        self.f.rows['models'][1]['restart_on_error'] = False
        self.f.set_running(desired, ready=ready)
        self.f.rows['workers'][4]['status']['gpu_devices'][0]['memory']['total'] = (1 << 30) + 4
        for row in self.f.rows['model-instances'].values():
            if row['state'] == 'pending':
                row['state_message'] = 'No suitable workers.'
        if state == 'unreachable':
            self.set_unreachable_pending(ready + 1)
        row = self.f.rows['model-instances'][ready + 1]
        if state == 'error':
            row.update(worker_id=4, gpu_indexes=[0], computed_resource_claim={'vram': {'0': 4}})
        row.update(state=state, state_message='Worker or runtime unavailable')

    async def test_error_at_floor_holds_then_same_model_can_grow_on_idle_capacity(self):
        self.set_mixed_cohort(ready=0, desired=6, state='error')
        self.assertEqual(await self.observe_for(180), 'confirmed')
        for _ in range(4):
            self.f.now += 1
            self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual(await self.f.advance(), 'pending_hold')
        self.assertEqual([row['replicas'] for row in self.f.writes], [5, 4, 3, 2, 1])
        self.assertEqual(set(self.f.rows['model-instances']), {1})
        self.assertEqual(self.f.rows['model-instances'][1]['state'], 'error')
        self.f.rows['workers'][5] = worker(5)
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual(self.f.writes[-1]['replicas'], 2)

    async def test_unreachable_without_pending_releases_old_target_and_preserves_ready(self):
        self.set_mixed_cohort(ready=1, desired=2, state='unreachable')
        await self.f.advance()
        control = self.f.observer.pending_control
        data = control.read()
        data['models']['1'].update(phase='holding', target=2, expected=2)
        control.path.write_text(json.dumps(data))
        self.assertEqual(await self.observe_for(179), 'pending_observation')
        self.assertFalse(self.f.writes)
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual(set(self.f.rows['model-instances']), {1})
        self.assertEqual(self.f.rows['models'][1]['ready_replicas'], 1)
        self.assertEqual(await self.f.advance(), 'pending_hold')

    async def test_unreachable_with_spare_capacity_does_not_trigger_contraction(self):
        self.set_mixed_cohort(ready=1, desired=2, state='unreachable')
        self.f.rows['workers'][5] = worker(5)
        await self.observe_for(180)
        self.assertFalse(any(w['replicas'] < 2 for w in self.f.writes))

    async def test_unreachable_with_possible_score_tie_protects_healthy(self):
        self.set_mixed_cohort(ready=1, desired=2, state='unreachable')
        proof = json.loads(self.proof.read_text())
        proof['scores']['status'] = 22
        self.proof.write_text(json.dumps(proof))
        self.assertEqual(await self.observe_for(180), 'native_scale_down_proof_required')
        self.assertFalse(self.f.writes)

    async def enter_native_retry(self):
        await self.observe_for(170)
        row = self.f.rows['model-instances'][2]
        row['state'] = 'analyzing'
        self.f.now += 5
        await self.f.advance()
        return row

    async def test_native_retry_freezes_verified_seconds_until_shortage_is_confirmed_again(self):
        row = await self.enter_native_retry()
        self.f.now += 15
        await self.f.advance()
        decision = self.f.observer.view['plan']['pending_control'][1]
        self.assertEqual((decision['state'], decision['observed_for_s']), ('reanalyzing', 170))
        self.assertEqual(self.f.writes, [])
        row['state'] = 'pending'
        self.f.now += 1
        self.assertEqual(await self.observe_for(9), 'pending_observation')
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual([r['replicas'] for r in self.f.writes], [2, 1])
        self.assertEqual(set(self.f.rows['model-instances']), {1})

    async def test_retry_credit_requires_same_capacity_ready_ids_and_unassigned_cohort(self):
        for change in ('capacity', 'ready_id', 'pending_id', 'reason', 'assigned', 'claim', 'too_long', 'gap', 'pause'):
            with self.subTest(change=change):
                self.f.observer.pending_control.interrupted()
                self.f.set_running(3, ready=1)
                rows = self.f.rows['model-instances']
                for i in (2, 3):
                    rows[i]['state_message'] = 'No suitable workers.'
                row = await self.enter_native_retry()
                if change == 'capacity':
                    self.f.rows['workers'][4]['status']['gpu_devices'][0]['memory']['total'] += 1
                elif change in ('ready_id', 'pending_id'):
                    i = 1 if change == 'ready_id' else 2
                    rows[4] = rows.pop(i)
                    rows[4]['id'] = 4
                elif change == 'reason':
                    rows[3]['state_message'] = 'Waiting for model files'
                elif change == 'assigned':
                    row['worker_id'] = 4
                elif change == 'claim':
                    row['computed_resource_claim'] = {'vram': {'0': 4}}
                elif change == 'too_long':
                    await self.observe_for(61)
                elif change == 'gap':
                    self.f.observer.pending_control.interrupted()
                elif change == 'pause':
                    self.f.state.pause()
                    self.f.state.set_paused(False, pending_guard=self.f.journal.read)
                self.f.now += 1
                await self.f.advance()
                row.update(state='pending', worker_id=None, computed_resource_claim=None)
                rows[3]['state_message'] = 'No suitable workers.'
                self.f.now += 1
                self.assertEqual(await self.observe_for(10), 'pending_observation')
                self.assertEqual(self.f.writes, [])

    async def test_reason_change_on_final_native_read_prevents_pending_removal(self):
        await self.observe_for(179)
        original = self.f.writer.request
        async def changed_reason(method, path, body=None):
            if path.startswith('/v2/model-instances?'):
                self.f.rows['model-instances'][2]['state_message'] = 'Waiting for model files'
            return await original(method, path, body)
        self.f.writer.request = changed_reason
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'native_snapshot_changed')
        self.assertEqual(self.f.writes, [])

    async def test_unsent_pending_contraction_releases_receipt_and_rechecks_shortage(self):
        await self.observe_for(179)
        original = self.f.writer.request
        async def refused(method, path, body=None):
            if method == 'PUT':
                raise ManagementConnectUnavailable()
            return await original(method, path, body)
        self.f.writer.request = refused
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'downscale_retry_scheduled')
        self.assertIsNone(self.f.journal.read())
        self.assertIsNone(self.f.observer.pending_control.read()['models']['1']['request'])
        self.f.writer.request = original
        self.f.now += 1
        self.f.rows['model-instances'][2]['state'] = 'analyzing'
        self.assertEqual(await self.f.advance(), 'pending_observation')
        self.assertEqual(self.f.writes, [])
        self.f.now += 1
        self.f.rows['model-instances'][2]['state'] = 'pending'
        self.assertEqual(await self.f.advance(), 'downscale_retry_backoff')
        self.f.now += 3
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual([r['replicas'] for r in self.f.writes], [2])

    async def test_four_of_sixteen_survive_periodic_native_retry_and_twelve_write_readbacks(self):
        raw = config(mode='apply')
        raw['models']['1']['max_replicas'] = 32
        raw['reconcile']['stability_s'] = 0
        self.f.policy = ControlPolicy(raw, allow_apply=True)
        self.f.refresh_value = self.f.policy
        self.f.writer.model_caps = {1: 32}
        self.f.set_running(16, ready=4)
        self.f.rows['workers'][4]['status']['gpu_devices'][0]['memory']['total'] = (1 << 30) + 16
        rows = self.f.rows['model-instances']
        for row in rows.values():
            if row['state'] == 'pending':
                row['state_message'] = 'No suitable workers.'
        await self.observe_for(170)
        for row in rows.values():
            if row['state'] == 'pending':
                row['state'] = 'analyzing'
        self.f.now += 10
        await self.f.advance()
        for row in rows.values():
            if row['state'] == 'analyzing':
                row['state'] = 'pending'
        self.f.now += 10
        self.assertEqual(await self.observe_for(10), 'confirmed')
        for _ in range(11):
            self.f.now += 10
            self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual([r['replicas'] for r in self.f.writes], list(range(15, 3, -1)))
        self.assertEqual(set(rows), {1, 2, 3, 4})
        self.assertEqual(await self.f.advance(), 'pending_hold')

    async def test_altered_native_sources_cannot_enable_the_relaxed_guard(self):
        data = json.loads(self.proof.read_text()); data['source_sha256'] = {}
        self.proof.write_text(json.dumps(data))
        self.assertEqual(await self.observe_for(180), 'native_scale_down_proof_required')
        self.assertEqual(self.f.writes, [])

    async def test_pending_resolution_resets_observation(self):
        await self.observe_for(100)
        self.f.set_running(1)
        await self.f.advance()
        self.assertEqual([r['replicas'] for r in self.f.writes], [2])  # Normal growth stays immediate.
        self.f.set_running(3, ready=1)
        for r in self.f.rows['model-instances'].values():
            if r['state'] == 'pending': r['state_message'] = 'No suitable workers.'
        self.f.now += 1
        self.assertEqual(await self.observe_for(179), 'pending_observation')
        self.assertEqual([r['replicas'] for r in self.f.writes], [2])

    async def test_three_models_converge_to_four_ten_fifteen_and_hold_without_rebalancing(self):
        raw = config(mode='apply'); raw['models'] = {
            str(i): {'max_replicas': cap, 'weight': i, 'min_replicas': 1}
            for i, cap in [(1, 10), (2, 20), (3, 20)]}
        raw['reconcile']['stability_s'] = 0
        self.f.policy = ControlPolicy(raw, allow_apply=True); self.f.refresh_value = self.f.policy
        self.f.writer.model_caps = {1: 10, 2: 20, 3: 20}
        self.f.rows['models'] = {}; self.f.rows['model-instances'] = {}; ident = 0; protected = set()
        for key, desired, ready in [(1, 10, 4), (2, 20, 10), (3, 20, 15)]:
            self.f.rows['models'][key] = {**model(), 'id': key, 'replicas': desired,
                                           'ready_replicas': ready, 'placement_strategy': 'spread'}
            for slot in range(desired):
                ident += 1
                row = dict(id=ident, model_id=key, worker_id=None, gpu_indexes=None,
                           state='pending', state_message='No suitable workers.')
                if slot < ready:
                    row.update(state='running', worker_id=4, gpu_indexes=[0], computed_resource_claim={'vram': {'0': 4}})
                    protected.add(ident)
                self.f.rows['model-instances'][ident] = row
        self.f.rows['workers'][4]['status']['gpu_devices'][0]['memory'].update(total=(1 << 30) + 116, allocated=116)
        self.f.state.adopt(self.f.policy, self.f.rows['models'], expected_targets={1: 10, 2: 20, 3: 20})
        self.assertEqual(await self.observe_for(179), 'pending_observation')
        self.assertEqual(self.f.writes, [])
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        for _ in range(20):
            self.f.now += 1
            self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual({i: r['replicas'] for i, r in self.f.rows['models'].items()}, {1: 4, 2: 10, 3: 15})
        self.assertEqual(set(self.f.rows['model-instances']), protected)
        for _ in range(5):
            self.f.now += 10
            self.assertEqual(await self.f.advance(), 'pending_hold')
        self.assertEqual(len(self.f.writes), 21)

    async def test_failed_full_read_resets_timer_not_holding_receipt(self):
        await self.observe_for(100)
        original = self.f.listing
        async def fail(*args): raise ConnectionError()
        self.f.listing = fail
        await self.f.advance()
        self.f.listing = original; self.f.now += 1
        self.assertEqual(await self.observe_for(179), 'pending_observation')
        self.assertEqual(self.f.writes, [])

    async def test_observation_gap_and_process_rebuild_do_not_credit_unobserved_time(self):
        await self.observe_for(100)
        self.f.now += 100
        self.assertEqual(await self.f.advance(), 'pending_observation')
        self.f.observer.pending_control = PendingControl(self.f.state, clock=lambda: self.f.now)
        self.assertEqual(await self.observe_for(179), 'pending_observation')
        self.assertEqual(self.f.writes, [])

    async def test_ready_changes_during_observation_use_latest_ready_without_resetting_180(self):
        raw = config(mode='apply'); raw['models']['1']['max_replicas'] = 8
        raw['reconcile']['stability_s'] = 0
        self.f.policy = ControlPolicy(raw, allow_apply=True); self.f.refresh_value = self.f.policy
        self.f.writer.model_caps = {1: 8}; self.f.set_running(5, ready=1)
        for r in self.f.rows['model-instances'].values():
            if r['state'] == 'pending': r['state_message'] = 'No suitable workers.'
        await self.observe_for(170)
        self.f.set_running(5, ready=2)
        for r in self.f.rows['model-instances'].values():
            if r['state'] == 'pending': r['state_message'] = 'No suitable workers.'
        self.f.now += 10
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual(self.f.observer.view['plan']['policy_target'][1], 2)

    async def test_floor_two_with_zero_ready_and_no_resource_stops_at_two_pending(self):
        raw = config(mode='apply'); raw['models']['1'].update(max_replicas=8, min_replicas=2)
        raw['reconcile']['stability_s'] = 0
        self.f.policy = ControlPolicy(raw, allow_apply=True); self.f.refresh_value = self.f.policy
        self.f.writer.model_caps = {1: 8}; self.f.set_running(5, ready=0)
        self.f.rows['workers'][4]['state'] = 'not_ready'
        for r in self.f.rows['model-instances'].values(): r['state_message'] = 'No available workers'
        self.assertEqual(await self.observe_for(180), 'confirmed')
        for _ in range(2):
            self.f.now += 1; self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual([x['replicas'] for x in self.f.writes], [4, 3, 2])
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'pending_hold')
        self.assertEqual(self.f.rows['models'][1]['replicas'], 2)
        self.assertEqual(len(self.f.rows['model-instances']), 2)

    async def test_hold_survives_restart_but_new_real_capacity_releases_it(self):
        await self.observe_for(180); self.f.now += 1; await self.f.advance()
        self.f.observer.pending_control = PendingControl(self.f.state, clock=lambda: self.f.now)
        self.assertEqual(await self.f.advance(), 'pending_hold')
        self.f.rows['workers'][5] = worker(5); self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmed')
        self.assertEqual([x['replicas'] for x in self.f.writes], [2, 1, 2])

    async def test_pause_at_deadline_cannot_be_overridden_and_resume_rechecks_inputs(self):
        await self.observe_for(170); self.f.state.pause(); self.f.now += 10
        self.assertEqual(await self.f.advance(), 'controller_paused')
        self.assertEqual(self.f.writes, [])
        self.f.state.set_paused(False, pending_guard=self.f.journal.read)
        self.assertEqual(await self.f.advance(), 'confirmed')

    async def test_unknown_write_is_not_reissued_at_or_after_observation_deadline(self):
        self.f.outcome = 'before_commit_timeout'
        self.assertEqual(await self.observe_for(180), 'unresolved')
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'unresolved')
        self.assertEqual(len(self.f.writes), 1)
        self.assertIsNotNone(self.f.journal.read())

    async def test_unexpected_loss_of_protected_instance_keeps_confirmation_unresolved(self):
        original = self.f.writer.request
        self.f.outcome = 'defer_scale_down'
        async def request(method, path, body=None):
            result = await original(method, path, body)
            if method == 'PUT':
                del self.f.rows['model-instances'][1]
                self.f.rows['models'][1]['ready_replicas'] = 0
            return result
        self.f.writer.request = request
        self.assertEqual(await self.observe_for(180), 'confirmation_unresolved')
        self.assertIsNotNone(self.f.journal.read())
        self.f.now += 1
        self.assertEqual(await self.f.advance(), 'confirmation_unresolved')
        self.assertEqual(len(self.f.writes), 1)

    def test_v2_zero_minimums_are_rejected_but_v1_stays_compatible(self):
        for field in ('min_replicas', 'auto_scale_down_min_replicas', 'max_replicas'):
            raw = config(); raw['models']['1'][field] = 0
            with self.assertRaises(ValueError): ControlPolicy(raw)
