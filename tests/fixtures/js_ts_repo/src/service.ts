import { BaseRunner, Runner, formatId } from "./types";
import { sanitize } from "@/utils";

export class TaskService extends BaseRunner implements Runner {
  runAsync = (name: string): string => {
    return sanitize(name);
  };

  execute(task: string): string {
    const clean = this.runAsync(task);
    return formatId(clean);
  }
}

export function evaluateComplex(flag: boolean, items: number[]): number {
  let total = 0;
  if (flag && items.length > 0) {
    for (const item of items) {
      if (item > 10 || item < 0) {
        total += item > 20 ? 2 : 1;
      } else {
        switch (item) {
          case 1:
            total += 1;
            break;
          case 2:
            total += 2;
            break;
          default:
            total += 0;
        }
      }
    }
  }
  try {
    return total;
  } catch (_err) {
    return -1;
  }
}
