import { ListTodo } from 'lucide-react';
import { useCanvasStore } from '../../../stores/canvasStore';
import { registerCanvasRenderer } from '../../canvas/customCanvasRegistry';
import type { PersonalTask } from '../api';
import { TaskCanvas } from './TaskCanvas';
import { taskTitle } from './taskState';

/** Each task is its own canvas tab, so its renderer is registered under its id. */
export function openTaskCanvas(task: PersonalTask) {
  const renderer = 'personal-task:' + task.id;
  registerCanvasRenderer(renderer, { component: () => <TaskCanvas opened={task} />, icon: () => <ListTodo /> });
  useCanvasStore.getState().openCustom({ renderer, title: taskTitle(task).slice(0, 60) });
}
