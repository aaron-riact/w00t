import time
import logging
from dataclasses import dataclass, field
from queue import PriorityQueue
from typing import Callable, Optional

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

@dataclass(order=True)
class Task:
    """A formal hardware task wrapper with a strict mathematical priority tier."""
    priority: int  # Lower numbers = Higher priority (Standard Python PriorityQueue)
    name: str = field(compare=False)
    action: Callable = field(compare=False)  # The physical Python function to run

class HardwareRobot:
    """Low-level driver interface to execute physical robot actions safely."""
    def __init__(self):
        self.is_busy = False

    def execute(self, task_name: str, movement_routine: Callable):
        """Executes a hardcoded, perfectly predictable sequence with safety locks."""
        self.is_busy = True
        logging.info(f"🦾 ROBOT STARTING: [{task_name}]")
        try:
            # Execute the passed hardware trajectory function
            movement_routine()
            logging.info(f"✅ ROBOT COMPLETED: [{task_name}]")
        except Exception as e:
            logging.critical(f"❌ HARDWARE CRASH DURING {task_name}: {e}")
            # Route to a physical emergency stop routine here
        finally:
            self.is_busy = False

class CellOrchestrator:
    """The Specialized Dispatcher managing cell resources and task prioritization."""
    def __init__(self):
        self.robot = HardwareRobot()
        self.task_queue = PriorityQueue()
        
        # Real-time resource states (usually updated via Modbus, OPC UA, or MTConnect)
        self.cnc_1_has_finished_part = True
        self.cnc_2_has_finished_part = False
        self.inspection_bay_is_clear = True
        self.infeed_has_raw_material = True

    def poll_hardware_resources(self):
        """
        Scans the factory floor layout.
        Maps environmental states directly into prioritized tasks.
        """
        # PRIORITY 1 (CRITICAL): Prevent CNC 1 from sitting idle with a finished part
        if self.cnc_1_has_finished_part and self.inspection_bay_is_clear:
            self.task_queue.put(Task(priority=10, name="Unload CNC 1 to Inspection", action=self.routine_unload_cnc_1))
            
        # PRIORITY 2: Prevent CNC 2 from sitting idle with a finished part
        if self.cnc_2_has_finished_part and self.inspection_bay_is_clear:
            self.task_queue.put(Task(priority=20, name="Unload CNC 2 to Inspection", action=self.routine_unload_cnc_2))

        # PRIORITY 3: Keep machines fed if they are empty and raw stock is waiting
        if self.infeed_has_raw_material and not self.cnc_2_has_finished_part:
            self.task_queue.put(Task(priority=30, name="Load Raw Part to CNC 2", action=self.routine_load_cnc_2))

    def run_dispatcher_loop(self):
        """The core execution engine. Linear, un-random, and 100% trace-logged."""
        logging.info("Starting Specialized Task Dispatcher...")
        
        # 1. Scan the environment and populate what can be done right now
        self.poll_hardware_resources()

        # 2. Process tasks based on clear, deterministic priority rules
        while not self.task_queue.empty():
            if not self.robot.is_busy:
                # Grab the absolute highest priority task off the stack
                current_task: Task = self.task_queue.get()
                
                # Double-check resource changes right before pulling the physical trigger
                if self.verify_preconditions(current_task.name):
                    self.robot.execute(current_task.name, current_task.action)
                    self.update_resource_effects(current_task.name)
                else:
                    logging.warning(f"⚠️ Preconditions dropped for [{current_task.name}]. Skipping task.")
                    
            time.sleep(0.1)
            
        logging.info("Cell cycle complete. No active valid tasks remaining.")

    def verify_preconditions(self, task_name: str) -> bool:
        """Acts exactly like a Petri Net Transition guard."""
        if "Unload CNC 1" in task_name:
            return self.cnc_1_has_finished_part and self.inspection_bay_is_clear
        if "Load Raw Part" in task_name:
            return self.infeed_has_raw_material
        return True

    def update_resource_effects(self, task_name: str):
        """Acts exactly like consuming/producing tokens in a Petri Net."""
        if "Unload CNC 1" in task_name:
            self.cnc_1_has_finished_part = False
            self.inspection_bay_is_clear = False
        elif "Load Raw Part" in task_name:
            self.infeed_has_raw_material = False

    # ----------------------------------------------------
    # RIGID HARDWARE ROUTINES (The Low-Level Execution)
    # ----------------------------------------------------
    def routine_unload_cnc_1(self):
        logging.info("  -> robot.set_tcp(GRIPPER_FACE)")
        logging.info("  -> robot.move_joints([45, -90, 45, 0, 90, 0])") # Trajectory into CNC 1
        logging.info("  -> gripper.close()")
        logging.info("  -> robot.update_payload(3.2kg)")
        logging.info("  -> robot.move_joints([0, -45, 45, 0, 90, 0])") # Move to Inspection Bay

    def routine_unload_cnc_2(self):
        logging.info("  -> robot.set_tcp(GRIPPER_FACE)")
        logging.info("  -> robot.move_joints([-45, -90, 45, 0, 90, 0])") # Trajectory into CNC 2
        logging.info("  -> gripper.close()")
        logging.info("  -> robot.update_payload(3.2kg)")

    def routine_load_cnc_2(self):
        logging.info("  -> robot.move_joints([90, -45, 0, 0, 45, 0])") # Pick from infeed

if __name__ == "__main__":
    orchestrator = CellOrchestrator()
    orchestrator.run_dispatcher_loop()

