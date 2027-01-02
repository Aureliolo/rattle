/-
Copyright 2026 Rattle Foundation contributors
SPDX-License-Identifier: Apache-2.0

A first property of the translated kernel: what `add_param` in kernels/proved/kernel/src/level.rs does.
-/
import Aeneas
import Kernel.Funs
open Aeneas Aeneas.Std Result
namespace antt_proved_kernel

/-- What a level in the making says of parameter `i`: 0, or one more than its offset. -/
def offset (v : alloc.vec.Vec Std.U64) (i : Nat) : Nat := ((v.val[i]?).map (·.val)).getD 0

theorem offset_push (v w : alloc.vec.Vec Std.U64) (h : w.val = v.val ++ [0#u64]) (i : Nat) :
    offset w i = offset v i := by
  unfold offset
  rw [h, List.getElem?_append]
  split
  · rfl
  · rename_i hi
    have : v.val[i]? = none := by simp; omega
    rw [this]
    cases hj : i - v.val.length <;> simp

theorem add_param_loop_spec (sum : level.Sum) (p : Std.Usize) (hp : p.val < Usize.max) :
    level.add_param_loop sum p ⦃ c v =>
      c = sum.constant ∧ p.val < v.val.length ∧ ∀ i, offset v i = offset sum.offsets i ⦄ := by
  unfold level.add_param_loop
  by_cases h : sum.offsets.val.length ≤ p.val
  · simp only [show (alloc.vec.Vec.len sum.offsets ≤ p) by scalar_tac, ite_true]
    step as ⟨v, hv⟩
    have hl : v.val.length = sum.offsets.val.length + 1 := by simp [hv]
    step with add_param_loop_spec { sum with offsets := v } p hp as ⟨c, w, hc, hw, ho⟩
    exact ⟨hc, hw, fun i => (ho i).trans (offset_push _ _ hv i)⟩
  · simp only [show ¬ (alloc.vec.Vec.len sum.offsets ≤ p) by scalar_tac, ite_false]
    simp
    omega
termination_by p.val + 1 - sum.offsets.val.length
decreasing_by simp_all; omega

theorem offset_set (v : alloc.vec.Vec Std.U64) (p : Std.Usize) (x : Std.U64) (h : p.val < v.val.length)
    (i : Nat) : offset (v.set p x) i = if i = p.val then x.val else offset v i := by
  unfold offset
  simp only [alloc.vec.Vec.set_val_eq, List.getElem?_set]
  by_cases hi : p.val = i
  · subst hi; simp [h]
  · simp [hi, Ne.symm hi]

theorem add_constant_spec (sum : level.Sum) (n : Std.U64) :
    level.add_constant sum n ⦃ r =>
      r.offsets = sum.offsets ∧ r.constant.val = max sum.constant.val n.val ⦄ := by
  unfold level.add_constant
  split <;> simp <;> scalar_tac

/-- `add_param` joins `p + k`. It never fails if `k + 1` is a word and the vector has room for `p`, and then it
changes nothing but the constant and what is said of `p`. -/
theorem add_param_spec (sum : level.Sum) (p : Std.Usize) (k : Std.U64) (hp : p.val < Usize.max)
    (hk : k.val < U64.max) :
    level.add_param sum p k ⦃ r =>
      r.constant.val = max sum.constant.val k.val ∧
      ∀ i, offset r.offsets i =
        if i = p.val then max (offset sum.offsets i) (k.val + 1) else offset sum.offsets i ⦄ := by
  unfold level.add_param
  step with add_param_loop_spec as ⟨c, v, hc, hv, ho⟩
  step as ⟨more, hm⟩
  step as ⟨old, hold⟩
  have hoff : offset v p.val = old.val := by simp [offset, hold, hv]
  have joined (w : alloc.vec.Vec Std.U64) (hw : ∀ i, offset w i = if i = p.val then more.val ⊔ old.val else offset v i) :
      level.add_constant { constant := c, offsets := w } k ⦃ r =>
        r.constant.val = max sum.constant.val k.val ∧
        ∀ i, offset r.offsets i =
          if i = p.val then max (offset sum.offsets i) (k.val + 1) else offset sum.offsets i ⦄ := by
    step with add_constant_spec as ⟨r, hr, hc'⟩
    refine ⟨by simp_all, fun i => ?_⟩
    rw [hr, hw i, ← ho i]
    split
    · rename_i hi; subst hi; rw [hoff, hm, Nat.max_comm]
    · rfl
  by_cases h : old < more
  · simp only [h, ite_true]
    step as ⟨got, _, hback⟩
    obtain ⟨_, back⟩ := got
    simp only at hback
    subst hback
    simp
    exact joined _ fun i => by rw [offset_set v p more hv i, Nat.max_eq_left (by scalar_tac)]
  · simp only [h, ite_false]
    simp
    exact joined _ fun i => by
      split
      · rename_i hi; subst hi; rw [hoff, Nat.max_eq_right (by scalar_tac)]
      · rfl

end antt_proved_kernel

#print axioms antt_proved_kernel.add_param_spec
