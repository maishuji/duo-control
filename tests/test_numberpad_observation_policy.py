"""Pure policy ticks: no providers, devices, services, clocks or worker threads."""

import math
import unittest
from dataclasses import FrozenInstanceError, replace

from integrations.numberpad.controller import State
from integrations.numberpad.observation_policy import (
    Action,
    Decision,
    Epoch,
    Evaluator,
    Observation,
    Policy,
    Reading,
)


class ObservationPolicyTests(unittest.TestCase):
    def setUp(self):
        self.epoch = Epoch("instance", "selection-lifetime", 4, 2)
        self.policy = Policy(revision=2)
        self.observation = Observation(
            epoch=self.epoch, sequence=1, captured_at=100.0,
            mode=State.ENABLED, busy=False, system_numlock=Reading.ON,
            touchpad_enabled=Reading.ON, awake=True, active_contacts=0,
            owned_keys_down=0, conflicting_keys_down=0, last_activity_at=50.0,
        )

    def evaluate(self, observation=None, policy=None, *, evaluator=None, now=100.0,
                 current=None):
        return (evaluator or Evaluator()).evaluate(
            observation or self.observation, policy or self.policy,
            current=current or self.epoch, now=now,
        )

    def assert_action(self, expected, observation=None, policy=None, **kwargs):
        decision = self.evaluate(observation, policy, **kwargs)
        self.assertIs(decision.action, expected, decision.reason)
        return decision

    def test_defaults_zero_timeouts_do_not_idle_or_disable(self):
        self.assertEqual(self.policy.disable_due_inactivity_time, 0)
        self.assertEqual(self.policy.idle_time, 0)
        self.assertFalse(self.policy.idle_enabled)
        self.assertFalse(self.policy.sys_numlock_enables_numpad)
        self.assertFalse(self.policy.touchpad_disables_numpad)
        self.assert_action(Action.NONE)
        policy = replace(self.policy, idle_enabled=True)
        self.assert_action(Action.NONE, policy=policy)

    def test_known_system_off_requests_explicit_disable(self):
        observation = replace(self.observation, system_numlock=Reading.OFF)
        decision = self.assert_action(Action.DISABLE, observation)
        self.assertIs(decision.desired_enabled, False)
        self.assertEqual(decision.epoch, self.epoch)
        self.assertEqual((decision.sequence, decision.captured_at), (1, 100.0))
        self.assert_action(Action.NONE, replace(observation, mode=State.DISABLED))

    def test_known_system_on_enables_only_when_configured(self):
        observation = replace(self.observation, mode=State.DISABLED)
        self.assert_action(Action.NONE, observation)
        decision = self.assert_action(
            Action.ENABLE, observation,
            replace(self.policy, sys_numlock_enables_numpad=True),
        )
        self.assertIs(decision.desired_enabled, True)

    def test_unknown_and_error_are_not_off_or_activation_evidence(self):
        policy = replace(self.policy, sys_numlock_enables_numpad=True)
        for reading in (Reading.UNKNOWN, Reading.ERROR):
            for mode in (State.ENABLED, State.DISABLED):
                with self.subTest(reading=reading, mode=mode):
                    self.assert_action(Action.NONE, replace(
                        self.observation, mode=mode, system_numlock=reading,
                    ), policy)
        self.assertIsNot(Reading.UNKNOWN, Reading.ERROR)

    def test_touchpad_off_wins_over_system_on_and_idle(self):
        policy = replace(self.policy, sys_numlock_enables_numpad=True,
                         touchpad_disables_numpad=True,
                         idle_enabled=True, idle_time=10)
        observation = replace(self.observation, touchpad_enabled=Reading.OFF)
        self.assert_action(Action.DISABLE, observation, policy)
        self.assert_action(Action.NONE, replace(observation, mode=State.DISABLED), policy)
        self.assert_action(Action.NONE, observation)  # Policy disabled, not inferred.

    def test_unknown_touchpad_blocks_activation_only_when_configured(self):
        for reading in (Reading.UNKNOWN, Reading.ERROR):
            observation = replace(self.observation, mode=State.DISABLED,
                                  touchpad_enabled=reading)
            policy = replace(self.policy, sys_numlock_enables_numpad=True,
                             touchpad_disables_numpad=True)
            self.assert_action(Action.NONE, observation, policy)
            self.assert_action(Action.ENABLE, observation,
                               replace(policy, touchpad_disables_numpad=False))
            self.assert_action(Action.NONE, replace(observation, mode=State.ENABLED), policy)

    def test_known_disable_is_not_hidden_by_unrelated_reader_error(self):
        policy = replace(self.policy, touchpad_disables_numpad=True)
        self.assert_action(Action.DISABLE, replace(
            self.observation, system_numlock=Reading.OFF,
            touchpad_enabled=Reading.ERROR,
        ), policy)
        self.assert_action(Action.DISABLE, replace(
            self.observation, system_numlock=Reading.ERROR,
            touchpad_enabled=Reading.OFF,
        ), policy)

    def test_inactivity_disable_has_priority_over_idle(self):
        policy = replace(self.policy, idle_enabled=True, idle_time=10,
                         disable_due_inactivity_time=20)
        self.assert_action(Action.DISABLE, policy=policy)
        self.assert_action(Action.DISABLE, replace(self.observation, awake=False), policy)
        self.assert_action(Action.DISABLE, replace(self.observation, owned_keys_down=1), policy)

    def test_source_threshold_is_strictly_greater_not_equal(self):
        for option, action in (("idle_time", Action.IDLE),
                               ("disable_due_inactivity_time", Action.DISABLE)):
            policy = replace(self.policy, idle_enabled=True, **{option: 50})
            with self.subTest(option=option):
                self.assert_action(Action.NONE, policy=policy)
                self.assert_action(action, replace(self.observation, captured_at=100.01),
                                   policy, now=100.01)
                self.assert_action(Action.NONE, replace(self.observation, captured_at=99.99),
                                   policy, now=99.99)

    def test_idle_needs_enabled_acknowledged_awake_all_up_and_empty_ledger(self):
        policy = replace(self.policy, idle_enabled=True, idle_time=10)
        decision = self.assert_action(Action.IDLE, policy=policy)
        self.assertIsNone(decision.desired_enabled)
        for field, values in (("mode", (State.DISABLED, State.UNKNOWN)),
                              ("awake", (False, None)),
                              ("active_contacts", (1, None)),
                              ("owned_keys_down", (1, None)),
                              ("conflicting_keys_down", (1, None)),
                              ("busy", (True,))):
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assert_action(Action.NONE, replace(self.observation, **{field: value}), policy)

    def test_busy_unknown_mode_and_contact_or_conflict_prevent_all_actions(self):
        policy = replace(self.policy, sys_numlock_enables_numpad=True)
        for mode, reading in ((State.ENABLED, Reading.OFF),
                              (State.DISABLED, Reading.ON)):
            observation = replace(self.observation, mode=mode, system_numlock=reading)
            for changes in ({"busy": True}, {"mode": State.UNKNOWN},
                            {"active_contacts": 1}, {"active_contacts": None},
                            {"conflicting_keys_down": 1}, {"conflicting_keys_down": None},
                            {"owned_keys_down": None}):
                with self.subTest(mode=mode, changes=changes):
                    self.assert_action(Action.NONE, replace(observation, **changes), policy)
        self.assert_action(Action.NONE, replace(
            self.observation, mode=State.DISABLED, owned_keys_down=1,
        ), policy)

    def test_missing_activity_disables_timers_but_zero_is_a_real_timestamp(self):
        policy = replace(self.policy, idle_enabled=True, idle_time=10)
        self.assert_action(Action.NONE, replace(self.observation, last_activity_at=None), policy)
        self.assert_action(Action.IDLE, replace(self.observation, last_activity_at=0), policy)

    def test_future_activity_is_not_clamped_to_zero_or_used_for_timers(self):
        policy = replace(self.policy, idle_enabled=True, idle_time=10,
                         disable_due_inactivity_time=20)
        observation = replace(self.observation, last_activity_at=101)
        self.assert_action(Action.NONE, observation, policy)
        self.assert_action(Action.NONE, replace(observation, mode=State.DISABLED),
                           replace(policy, sys_numlock_enables_numpad=True))

    def test_poll_never_advances_activity_or_commits_requested_mode(self):
        evaluator = Evaluator()
        policy = replace(self.policy, idle_enabled=True, idle_time=10)
        self.assert_action(Action.IDLE, policy=policy, evaluator=evaluator)
        later = replace(self.observation, sequence=2, captured_at=101)
        self.assert_action(Action.IDLE, later, policy, evaluator=evaluator, now=101)
        self.assertEqual(later.last_activity_at, 50)
        self.assertTrue(later.awake)
        self.assertIs(later.mode, State.ENABLED)
        active = replace(later, sequence=3, captured_at=102, last_activity_at=101)
        self.assert_action(Action.NONE, active, policy, evaluator=evaluator, now=102)

    def test_threshold_uses_capture_not_later_evaluation_time(self):
        self.assert_action(Action.NONE, policy=replace(
            self.policy, idle_enabled=True, idle_time=50,
        ), now=100.5)

    def test_epoch_mismatches_and_config_revision_are_rejected(self):
        observation = replace(self.observation, system_numlock=Reading.OFF)
        for change in ({"instance": "replacement"}, {"lifetime": "replacement"},
                       {"generation": 5}, {"config_revision": 3}):
            with self.subTest(change=change):
                decision = self.assert_action(Action.NONE, observation,
                                             current=replace(self.epoch, **change))
                self.assertIn("epoch", decision.reason)
        decision = self.assert_action(Action.NONE, observation,
                                      replace(self.policy, revision=3))
        self.assertIn("revision", decision.reason)

    def test_duplicates_and_out_of_order_sequences_are_consumed_not_retried(self):
        evaluator = Evaluator()
        observation = replace(self.observation, sequence=4, system_numlock=Reading.OFF)
        self.assert_action(Action.DISABLE, observation, evaluator=evaluator)
        for seq in (4, 3, 0):
            decision = self.assert_action(Action.NONE, replace(observation, sequence=seq),
                                          evaluator=evaluator)
            self.assertIn("sequence", decision.reason)
        self.assert_action(Action.DISABLE, replace(observation, sequence=5), evaluator=evaluator)

    def test_busy_tick_has_no_backlog_when_busy_clears(self):
        evaluator = Evaluator()
        observation = replace(self.observation, busy=True, system_numlock=Reading.OFF)
        self.assert_action(Action.NONE, observation, evaluator=evaluator)
        self.assert_action(Action.NONE, replace(observation, busy=False), evaluator=evaluator)
        self.assert_action(Action.DISABLE, replace(observation, busy=False, sequence=2),
                           evaluator=evaluator)

    def test_sequence_does_not_reset_on_generation_or_config_change(self):
        evaluator = Evaluator()
        observation = replace(self.observation, system_numlock=Reading.OFF, sequence=4)
        self.assert_action(Action.DISABLE, observation, evaluator=evaluator)
        current = replace(self.epoch, generation=6, config_revision=3)
        policy = replace(self.policy, revision=3)
        self.assert_action(Action.NONE, replace(observation, epoch=current, sequence=1),
                           policy, evaluator=evaluator, current=current)
        self.assert_action(Action.DISABLE, replace(observation, epoch=current, sequence=5),
                           policy, evaluator=evaluator, current=current)

    def test_new_lifetime_can_restart_sequence_but_old_results_cannot_poison_it(self):
        evaluator = Evaluator()
        observation = replace(self.observation, system_numlock=Reading.OFF, sequence=4)
        self.assert_action(Action.DISABLE, observation, evaluator=evaluator)
        current = replace(self.epoch, instance="new-instance", lifetime="new-device")
        self.assert_action(Action.NONE, replace(observation, sequence=100),
                           evaluator=evaluator, current=current)
        self.assert_action(Action.DISABLE, replace(observation, epoch=current, sequence=0),
                           evaluator=evaluator, current=current)
        self.assert_action(Action.NONE, replace(observation, sequence=101),
                           evaluator=evaluator, current=current)
        self.assert_action(Action.DISABLE, replace(observation, epoch=current, sequence=1),
                           evaluator=evaluator, current=current)

    def test_expired_future_and_backward_capture_times_are_rejected(self):
        observation = replace(self.observation, system_numlock=Reading.OFF)
        self.assert_action(Action.DISABLE, observation, now=101)  # Exact age limit.
        self.assert_action(Action.NONE, observation, now=101.001)
        self.assert_action(Action.NONE, observation, now=99)
        evaluator = Evaluator()
        self.assert_action(Action.DISABLE, observation, evaluator=evaluator)
        self.assert_action(Action.NONE, replace(observation, sequence=2, captured_at=99),
                           evaluator=evaluator)
        self.assert_action(Action.NONE, replace(observation, sequence=3),
                           evaluator=evaluator, now=99.5)
        self.assert_action(Action.DISABLE, replace(observation, sequence=4, captured_at=101),
                           evaluator=evaluator, now=101)

    def test_invalid_clock_values_fail_closed_without_poisoning_next_tick(self):
        observation = replace(self.observation, system_numlock=Reading.OFF)
        for now in (math.nan, math.inf, -math.inf, -1, True, "100", 10 ** 1000):
            with self.subTest(now=repr(now)[:30]):
                evaluator = Evaluator()
                self.assert_action(Action.NONE, observation, evaluator=evaluator, now=now)
                replay = self.assert_action(Action.NONE, observation, evaluator=evaluator)
                self.assertIn("sequence", replay.reason)
                self.assert_action(Action.DISABLE, replace(observation, sequence=2),
                                   evaluator=evaluator)

    def test_future_tick_cannot_be_replayed_when_its_capture_time_arrives(self):
        evaluator = Evaluator()
        observation = replace(self.observation, captured_at=101, system_numlock=Reading.OFF)
        rejected = self.assert_action(Action.NONE, observation, evaluator=evaluator)
        self.assertIn("Future", rejected.reason)
        replay = self.assert_action(Action.NONE, observation, evaluator=evaluator, now=101)
        self.assertIn("sequence", replay.reason)
        # Neither the rejected future capture nor its replay advances clocks.
        self.assert_action(Action.DISABLE, replace(observation, sequence=2, captured_at=100),
                           evaluator=evaluator)

    def test_expired_tick_consumes_sequence_without_advancing_clocks(self):
        evaluator = Evaluator()
        observation = replace(self.observation, system_numlock=Reading.OFF)
        self.assert_action(Action.NONE, observation, evaluator=evaluator, now=102)
        replay = self.assert_action(Action.NONE, observation, evaluator=evaluator)
        self.assertIn("sequence", replay.reason)
        self.assert_action(Action.DISABLE, replace(observation, sequence=2, captured_at=101),
                           evaluator=evaluator, now=101)

    def test_backward_clock_rejections_cannot_be_replayed(self):
        for capture, now, reason in ((100, 99.5, "evaluation"), (99, 100, "capture")):
            with self.subTest(capture=capture, now=now):
                evaluator = Evaluator()
                observation = replace(self.observation, system_numlock=Reading.OFF)
                self.assert_action(Action.DISABLE, observation, evaluator=evaluator)
                rejected = replace(observation, sequence=2, captured_at=capture)
                decision = self.assert_action(Action.NONE, rejected, evaluator=evaluator, now=now)
                self.assertIn(reason, decision.reason)
                replay = self.assert_action(Action.NONE, replace(rejected, captured_at=100),
                                            evaluator=evaluator)
                self.assertIn("sequence", replay.reason)
                self.assert_action(Action.DISABLE, replace(observation, sequence=3),
                                   evaluator=evaluator)

    def test_future_activity_rejection_does_not_advance_accepted_clocks(self):
        evaluator = Evaluator()
        observation = replace(self.observation, system_numlock=Reading.OFF,
                              captured_at=101, last_activity_at=102)
        self.assert_action(Action.NONE, observation, evaluator=evaluator, now=101)
        replay = self.assert_action(Action.NONE, replace(observation, last_activity_at=50),
                                    evaluator=evaluator, now=101)
        self.assertIn("sequence", replay.reason)
        self.assert_action(Action.DISABLE, replace(observation, sequence=2, captured_at=100,
                                                  last_activity_at=50), evaluator=evaluator)

    def test_mismatched_epoch_or_policy_does_not_consume_current_sequence(self):
        observation = replace(self.observation, system_numlock=Reading.OFF)
        for change in ({"instance": "new-instance"}, {"lifetime": "new-lifetime"},
                       {"generation": 6}, {"config_revision": 3}):
            with self.subTest(change=change):
                evaluator = Evaluator()
                current = replace(self.epoch, **change)
                policy = replace(self.policy, revision=current.config_revision)
                # A delayed old-epoch tick has a higher sequence and a future time.
                self.assert_action(Action.NONE, replace(observation, sequence=100, captured_at=101),
                                   policy, evaluator=evaluator, current=current)
                self.assert_action(Action.DISABLE, replace(observation, epoch=current, sequence=0),
                                   policy, evaluator=evaluator, current=current)
                # A wrong policy revision must not consume a matching-epoch tick.
                wrong_policy = replace(policy, revision=policy.revision + 1)
                self.assert_action(Action.NONE, replace(observation, epoch=current, sequence=100),
                                   wrong_policy, evaluator=evaluator, current=current)
                self.assert_action(Action.DISABLE, replace(observation, epoch=current, sequence=1),
                                   policy, evaluator=evaluator, current=current)

    def test_temporal_rejection_sequence_survives_generation_and_policy_change(self):
        evaluator = Evaluator()
        observation = replace(self.observation, sequence=4, captured_at=101,
                              system_numlock=Reading.OFF)
        self.assert_action(Action.NONE, observation, evaluator=evaluator)
        current = replace(self.epoch, generation=6, config_revision=3)
        policy = replace(self.policy, revision=3)
        replay = self.assert_action(Action.NONE, replace(observation, epoch=current), policy,
                                    evaluator=evaluator, current=current, now=101)
        self.assertIn("sequence", replay.reason)
        self.assert_action(Action.DISABLE, replace(observation, epoch=current, sequence=5,
                                                  captured_at=100), policy,
                           evaluator=evaluator, current=current)

    def test_zero_age_budget_compares_mixed_int_and_float_times_exactly(self):
        base = 2 ** 53
        policy = replace(self.policy, max_observation_age=0)
        for capture, now in ((float(base), base + 1), (base + 1, float(base))):
            with self.subTest(capture=capture, now=now):
                observation = replace(self.observation, captured_at=capture,
                                      system_numlock=Reading.OFF)
                self.assert_action(Action.NONE, observation, policy, now=now)
        for capture, now in ((float(base), base), (base, float(base))):
            with self.subTest(equal_capture=capture, equal_now=now):
                observation = replace(self.observation, captured_at=capture,
                                      system_numlock=Reading.OFF)
                self.assert_action(Action.DISABLE, observation, policy, now=now)

    def test_age_limit_compares_exact_difference_not_rounded_subtraction(self):
        base = 2 ** 53
        observation = replace(self.observation, captured_at=float(base),
                              system_numlock=Reading.OFF)
        for limit, action in ((math.nextafter(1, 0), Action.NONE),
                              (1, Action.DISABLE), (math.nextafter(1, math.inf), Action.DISABLE)):
            with self.subTest(limit=limit):
                self.assert_action(action, observation,
                                   replace(self.policy, max_observation_age=limit), now=base + 1)
        # The exact difference exceeds the preceding float, but subtraction
        # rounds down to that float: 1 - 3*2**-55 rounds to nextafter(1, 0).
        observation = replace(observation, captured_at=3 * 2 ** -55, last_activity_at=None)
        self.assert_action(Action.NONE, observation,
                           replace(self.policy, max_observation_age=math.nextafter(1, 0)), now=1)

    def test_timer_thresholds_compare_exact_mixed_and_fractional_differences(self):
        base = 2 ** 53
        cases = ((base + 1, float(base), 0.5, True),
                 (float(base + 2), base + 1, 1, False),
                 (1, 3 * 2 ** -55, math.nextafter(1, 0), True))
        for name, action in (("idle_time", Action.IDLE),
                             ("disable_due_inactivity_time", Action.DISABLE)):
            for capture, activity, threshold, exceeds in cases:
                with self.subTest(timer=name, capture=capture, activity=activity):
                    observation = replace(self.observation, captured_at=capture,
                                          last_activity_at=activity)
                    policy = replace(self.policy, idle_enabled=True, **{name: threshold})
                    self.assert_action(action if exceeds else Action.NONE,
                                       observation, policy, now=capture)

    def test_zero_age_budget_and_large_finite_times(self):
        policy = replace(self.policy, max_observation_age=0)
        observation = replace(self.observation, system_numlock=Reading.OFF)
        self.assert_action(Action.DISABLE, observation, policy)
        self.assert_action(Action.NONE, observation, policy, now=100.01)
        huge = replace(observation, captured_at=1e308, last_activity_at=0)
        self.assert_action(Action.DISABLE, huge, replace(policy, disable_due_inactivity_time=1e307),
                           now=1e308)

    def test_evidence_valid_is_typed_and_distinct_from_a_policy_action(self):
        evaluator = Evaluator()
        busy = replace(self.observation, busy=True)
        decision = self.evaluate(busy, evaluator=evaluator)
        self.assertIs(decision.action, Action.NONE)
        self.assertIs(decision.evidence_valid, True)
        self.assertIs(self.evaluate(busy, evaluator=evaluator).evidence_valid, False)
        self.assertIs(self.evaluate(replace(busy, captured_at=101)).evidence_valid, False)
        self.assertIs(self.evaluate(replace(busy, epoch=replace(self.epoch, generation=5))).evidence_valid, False)

    def test_runtime_revision_is_an_exact_nonwrapping_uint64(self):
        for value in (-1, True, 1.0, 1 << 64):
            with self.assertRaises((TypeError, ValueError)):
                replace(self.observation, runtime_revision=value)
        self.assertEqual(replace(self.observation, runtime_revision=(1 << 64) - 1).runtime_revision,
                         (1 << 64) - 1)

    def test_values_are_immutable(self):
        decision = self.evaluate()
        self.assertIsInstance(decision, Decision)
        for value, field in ((self.epoch, "generation"), (self.policy, "revision"),
                             (self.observation, "sequence"), (decision, "action")):
            with self.subTest(value=type(value).__name__), self.assertRaises(FrozenInstanceError):
                setattr(value, field, None)

    def test_policy_rejects_nonfinite_negative_and_bool_timeouts(self):
        for name in ("disable_due_inactivity_time", "idle_time", "max_observation_age"):
            for value in (math.nan, math.inf, -math.inf, -1, True, "1", 10 ** 1000):
                with self.subTest(name=name, value=repr(value)[:30]), self.assertRaises((ValueError, TypeError)):
                    replace(self.policy, **{name: value})
        for name in ("sys_numlock_enables_numpad", "touchpad_disables_numpad", "idle_enabled"):
            with self.assertRaises((ValueError, TypeError)):
                replace(self.policy, **{name: 1})

    def test_source_values_and_counts_are_not_coerced_from_false_or_zero(self):
        for name in ("system_numlock", "touchpad_enabled"):
            for value in (False, True, 0, 1, None, "off"):
                with self.subTest(name=name, value=value), self.assertRaises((ValueError, TypeError)):
                    replace(self.observation, **{name: value})
        for name in ("active_contacts", "owned_keys_down", "conflicting_keys_down"):
            for value in (False, True, -1, 0.0):
                with self.assertRaises((ValueError, TypeError)):
                    replace(self.observation, **{name: value})

    def test_invalid_epochs_sequences_and_observation_timestamps_are_rejected(self):
        for name in ("generation", "config_revision"):
            for value in (-1, True, 1.0, 1 << 64):
                with self.assertRaises((ValueError, TypeError)):
                    replace(self.epoch, **{name: value})
        for value in (-1, True, 1.0, 1 << 64):
            with self.assertRaises((ValueError, TypeError)):
                replace(self.observation, sequence=value)
            with self.assertRaises((ValueError, TypeError)):
                replace(self.policy, revision=value)
        for name in ("captured_at", "last_activity_at"):
            for value in (math.nan, math.inf, -1, True, 10 ** 1000):
                with self.assertRaises((ValueError, TypeError)):
                    replace(self.observation, **{name: value})


if __name__ == "__main__":
    unittest.main()
