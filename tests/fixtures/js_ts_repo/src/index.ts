import { TaskService } from "./service";

export function main() {
  const svc = new TaskService();
  return svc.execute("Boot");
}

main();
