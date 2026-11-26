import Lean
import Lean.Util.CollectAxioms
open Lean

def kind (env : Environment) (info : ConstantInfo) : String :=
  match info with
  | .axiomInfo _ => "axiom"
  | .thmInfo _ => "theorem"
  | .defnInfo _ => "def"
  | .opaqueInfo _ => "opaque"
  | .inductInfo _ => if isStructure env info.name then "structure" else "inductive"
  | .quotInfo _ => "quotient"
  | .ctorInfo _ => "constructor"
  | .recInfo _ => "recursor"

/-- Import an explicit set of compiled modules and inspect only their own constants. -/
unsafe def main (args : List String) : IO Unit := do
  let out :: limit :: modules := args | throw (IO.userError "expected OUTPUT MAX_BYTES MODULE...")
  let some limit := limit.toNat? | throw (IO.userError "byte limit must be a natural number")
  if modules.isEmpty then throw (IO.userError "expected at least one module")
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let requested := modules.map String.toName
  let env ← importModules (requested.toArray.map fun m => {module := m, importAll := true}) {} (loadExts := true)
  let stream ← IO.FS.Handle.mk out .write
  let mut written := 0
  for i in [:env.header.modules.size] do
    let m := env.header.modules[i]!.module
    if !requested.contains m then continue
    for c in env.header.moduleData[i]!.constants do
      if (env.getModuleIdxFor? c.name).map (·.toNat) != some i then continue
      let ax ← (collectAxioms c.name : CoreM (Array Name)).toIO'
        {fileName := "<kit>", fileMap := default} {env := env}
      let val := (c.value? true).map Expr.getUsedConstants |>.getD #[]
      let row := Json.mkObj [
        ("name", toJson c.name.toString), ("module", toJson m.toString),
        ("kind", toJson (kind env c)), ("projection", toJson (env.isProjectionFn c.name)),
        ("instance", toJson (Meta.isInstanceCore env c.name)), ("internal", toJson c.name.isInternal),
        ("noncomputable", toJson (isNoncomputable env c.name)), ("unsafe", toJson c.isUnsafe),
        ("types",toJson (c.type.getUsedConstants.map Name.toString)),
        ("values",toJson (val.map Name.toString)), ("axioms",toJson (ax.map Name.toString))]
      let line := row.compress
      written := written + line.utf8ByteSize + 1
      if written > limit then throw (IO.userError "declaration dump exceeds byte limit")
      stream.putStrLn line
