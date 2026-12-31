-- SPDX-License-Identifier: Apache-2.0
import Darwin.TinyImage

/-! A probe for the canonical two-literal source below on Darwin ARM64.
The mapped model scripts the mapping and signal replies. We only describe
normal exit if reached. This does not implement Rattle source semantics,
validate a general Mach-O loader, or justify a compiler verdict. -/
open A64 Darwin.Stream Darwin.Exit Darwin.TinyImage
namespace Darwin.TinyClaim

/-- Read the answer from the modeled exit register before looking at the claim. -/
def observe (b : ByteArray) (x y : Nat) : Option Nat := do
  let l ← selectLayout b
  let s ← mapped l b x y
  let t ← run 12 s
  guard (t.pc = exitTarget)
  return (t.regs 0).toNat

theorem sound {b : ByteArray} {x y n : Nat} (ok : observe b x y = some n) :
    n = x + y ∧ n < 256 ∧
    ∃ l s t, selectLayout b = some l ∧ mapped l b x y = some s ∧
      run 12 s = some t ∧ t.pc = exitTarget ∧
      (∃ status, service ((t.regs 0).extractLsb' 0 32) (.normal status)) ∧
      ∀ status, service ((t.regs 0).extractLsb' 0 32) (.normal status) → status.toNat = n := by
  simp [observe, guard, Option.bind_eq_some_iff] at ok
  obtain ⟨l,sel,s,step,t,tail,pc,rfl⟩ := ok
  obtain ⟨_,_,_,_,_,fits,_,_,_,_,_,u,_,_,_,_,_,done,_,value,normal⟩ :=
    Darwin.TinyImage.linked step
  rw [tail] at done
  cases done
  refine ⟨value, value.symm ▸ fits, l,s,t,sel,step,tail,pc,⟨_,rfl⟩,?_⟩
  exact fun status h => (normal status h).trans value.symm

/-- One exact source grammar, including whitespace. The target is Darwin ARM64 only. -/
def source (x y n : Nat) : ByteArray :=
  ("#[total]\nfn main() -> u8 ensures { result ≡ " ++ toString n ++ " } { " ++
    toString x ++ " + " ++ toString y ++ " }\n").toUTF8

open Darwin.Selected Darwin.StartupSearch Darwin.Call Darwin.TinyReturn

def inputs (b : ByteArray) : Option (Nat × Nat) := do
  let .movZ 0 x 0 ← decode (BitVec.ofNat 32 (Darwin.EntryLayout.field b 0xc01c 4)) | none
  let .movZ 1 y 0 ← decode (BitVec.ofNat 32 (Darwin.EntryLayout.field b 0xc020 4)) | none
  return (x,y)

theorem recovered {b : ByteArray} {x y n : Nat} (ok : observe b x y = some n) :
    inputs b = some (x,y) := by
  obtain ⟨_,_,l,s,_,_,step,_⟩ := sound ok
  simp [mapped,reachFrom,guard,Option.bind_eq_some_iff] at step
  obtain ⟨_,_,h,_⟩ := step
  dsimp only [operands?] at h
  split at h
  · rename_i a
    simp [inputs,a.1,a.2.1]
  · cases h

/-- Derive the one accepted source from the image, without a supplied witness. -/
def expected (b : ByteArray) : Option ByteArray := do
  let (x,y) ← inputs b
  let n ← observe b x y
  return source x y n

theorem exactSource {src b : ByteArray} :
    expected b = some src ↔
    ∃ x y n, observe b x y = some n ∧ n = x+y ∧ src = source x y n := by
  constructor
  · intro ok
    cases eq : inputs b with
    | none => simp [expected,eq] at ok
    | some pair =>
      obtain ⟨x,y⟩ := pair
      cases obs : observe b x y with
      | none => simp [expected,eq,obs] at ok
      | some n =>
        simp [expected,eq,obs] at ok
        exact ⟨x,y,n,obs,(sound obs).1,ok.symm⟩
  · rintro ⟨x,y,n,obs,_,rfl⟩
    simp [expected,recovered obs,obs]

def acceptsSource (src b : ByteArray) : Bool := decide (expected b = some src)

theorem acceptsSource_iff {src b : ByteArray} :
    acceptsSource src b = true ↔
    ∃ x y n, observe b x y = some n ∧ n = x+y ∧ src = source x y n := by
  simp only [acceptsSource,decide_eq_true_eq,exactSource]

end Darwin.TinyClaim
