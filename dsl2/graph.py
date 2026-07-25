import networkx as nx
from pyvis.network import Network
import os

class VisualDispatcherCompiler:
    def __init__(self):
        # Create a Directed Graph structure
        self.graph = nx.DiGraph()
        
    def register_task_workflow(self, name: str, inputs: list[str], outputs: list[str]):
        """Compiles a text task rule into a visual workflow graph structure."""
        # Add the Task node itself (Visualized as a Rectangle/Box)
        self.graph.add_node(name, label=name, shape="box", color="#4D96FF", size=25)
        
        # Connect Input States -> Task (Like a Petri net input arc)
        for state in inputs:
            self.graph.add_node(state, label=state, shape="circle", color="#6BCB77")
            self.graph.add_edge(state, name)
            
        # Connect Task -> Output States (Like a Petri net output arc)
        for state in outputs:
            self.graph.add_node(state, label=state, shape="circle", color="#6BCB77")
            self.graph.add_edge(name, state)

    def generate_html_view(self, active_task_name: Optional[str] = None):
        """Compiles the memory graph into a dynamic web page view."""
        # Convert to an interactive PyVis canvas
        net = Network(directed=True, height="600px", width="100%", bgcolor="#222222", font_color="white")
        
        # Load our mathematical graph data into the visual generator
        net.from_nx(self.graph)
        
        # If a task is running, highlight it and its connected lines in bright orange
        if active_task_name:
            for node in net.nodes:
                if node['id'] == active_task_name:
                    node['color'] = '#FF6B6B'  # Active task turns coral red
                    node['size'] = 35
                    
        # Apply smooth industrial physics so nodes automatically arrange cleanly
        net.toggle_physics(True)
        
        # Save out the compiled structural file
        net.save_graph("workcell_workflow.html")
        print("Workflow map updated: Open 'workcell_workflow.html' to view the cell map.")

# --- COMPILE TIME SETUP ---
compiler = VisualDispatcherCompiler()

# Explicitly declare your task rules just like coding a Petri Net
compiler.register_task_workflow(
    name="Unload CNC 1",
    inputs=["CNC_1_Finished", "Inspection_Bay_Clear", "Robot_Available"],
    outputs=["Inspection_Running", "CNC_1_Empty", "Robot_Available"]
)

compiler.register_task_workflow(
    name="Load Raw Part CNC 2",
    inputs=["Infeed_Has_Material", "CNC_2_Empty", "Robot_Available"],
    outputs=["CNC_2_Running", "Robot_Available"]
)

# Simulate the runtime compiler updating when the robot fires a task
compiler.generate_html_view(active_task_name="Unload CNC 1")

