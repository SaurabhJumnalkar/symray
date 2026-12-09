import { legacyRun } from "./legacy.cjs";

export function runCli(arg) {
  return legacyRun(arg);
}

runCli("ok");
