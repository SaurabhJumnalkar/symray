import { TaskService } from "../src/service";
import { formatId } from "../src/utils";

export function testTaskService() {
  const svc = new TaskService();
  return svc.execute(formatId("Demo"));
}
