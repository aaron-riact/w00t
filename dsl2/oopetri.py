import time
import logging

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

class Place:
    """A mathematically strict state holder that contains tokens."""
    def __init__(self, name: str, initial_tokens: int = 0):
        self.name = name
        self.tokens = initial_tokens

class Transition:
    """A hard-coded conditional gate that transfers tokens and executes hardware code."""
    def __init__(self, name: str, inputs: list[Place], outputs: list[Place], action_callback=None):
        self.name = name
        self.inputs = inputs
        self.outputs = outputs
        self.action_callback = action_callback  # This is your Python hardware command

    def can_fire(self) -> bool:
        """Checks if all required input conditions/tokens are satisfied."""
        return all(p.tokens > 0 for p in self.inputs)

    def fire(self):
        """Atomically consumes input tokens, runs hardware logic, and produces output tokens."""
        if not self.can_fire():
            return False
            
        logging.info(f"TRANSITION FIRING: [ {self.name} ]")
        
        # 1. Consume tokens (Locking the resources)
        for p in self.inputs:
            p.tokens -= 1
            
        # 2. Execute the literal physical machine move
        if self.action_callback:
            try:
                self.action_callback()
            except Exception as e:
                logging.critical(f"HARDWARE ERROR during {self.name}: {e}")
                # Here you would route to an Emergency Stop place
                return False
                
        # 3. Produce tokens (Releasing the resources to the next stage)
        for p in self.outputs:
            p.tokens += 1
        return True

class CNCWorkcellNet:
    """The master Petri Net engine orchestrating the robot and machine."""
    def __init__(self):
        # Define Places (The exact state vector of your factory cell)
        self.p_infeed_ready = Place("Infeed_Has_Part", initial_tokens=1)
        self.p_robot_idle = Place("Robot_Arm_Idle", initial_tokens=1)
        self.p_robot_has_part = Place("Robot_Holding_Part", initial_tokens=0)
        self.p_cnc_ready = Place("CNC_Vise_Open_And_Ready", initial_tokens=1)
        self.p_cnc_running = Place("CNC_Machining_Cycle", initial_tokens=0)
        
        # Define Transitions and bind them directly to execution logic
        self.transitions = [
            Transition(
                name="Pick Part from Infeed",
                inputs=[self.p_infeed_ready, self.p_robot_idle],
                outputs=[self.p_robot_has_part],
                action_callback=self.hw_pick_sequence
            ),
            Transition(
                name="Load Part into CNC Vise",
                inputs=[self.p_robot_has_part, self.p_cnc_ready],
                outputs=[self.p_robot_idle, self.p_cnc_running],
                action_callback=self.hw_load_sequence
            )
        ]

    def hw_pick_sequence(self):
        """Lowest level python commands executing in order."""
        logging.info("HARDWARE: robot.set_tcp(EMPTY_GRIPPER)")
        logging.info("HARDWARE: robot.move_to_infeed()")
        logging.info("HARDWARE: gripper.close()")
        logging.info("HARDWARE: robot.update_payload(4.5kg)")

    def hw_load_sequence(self):
        """Safe, deterministic loading actions."""
        logging.info("HARDWARE: robot.move_to_cnc_chuck()")
        logging.info("HARDWARE: robot.set_tcp(PART_ENGAGEMENT_OFFSET)")
        logging.info("HARDWARE: gripper.open()")
        logging.info("HARDWARE: robot.update_payload(0.0kg)")
        logging.info("HARDWARE: cnc.clamp_vise()")

    def step_engine(self):
        """Scans the net linearly. Absolutely zero randomness or frame-skipping."""
        fired_any = False
        for t in self.transitions:
            if t.can_fire():
                t.fire()
                fired_any = True
        return fired_any

# Run the system loop
if __name__ == "__main__":
    cell = CNCWorkcellNet()
    logging.info("Starting safe Petri Net Orchestrator...")
    
    # Run the engine steps
    for _ in range(2): 
        cell.step_engine()
        time.sleep(0.5)

