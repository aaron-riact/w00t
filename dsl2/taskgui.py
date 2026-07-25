from nicegui import ui
import asyncio

# Shared state between your dispatcher and the visual UI
cell_ui_data = {
    "robot_status": "IDLE",
    "queue": ["Load CNC 2", "Refill Infeed"],
    "cnc_1": "RUNNING",
    "cnc_2": "FINISHED_PART"
}

@ui.page('/')
def main_dashboard():
    ui.label('Industrial Workcell Dispatcher').classes('text-2xl font-bold')
    
    # Live updating Robot Status Card
    with ui.card().classes('w-full bg-slate-100'):
        ui.label('Robot Status').classes('font-bold')
        # Binds the UI text directly to your Python dictionary key
        ui.label().bind_text_from(cell_ui_data, 'robot_status').classes('text-xl text-blue-600')

    # Visual Grid of the Machines
    with ui.row():
        with ui.card().classes('bg-green-100'):
            ui.label('CNC Machine 1')
            ui.label().bind_text_from(cell_ui_data, 'cnc_1')
        with ui.card().classes('bg-amber-100'):
            ui.label('CNC Machine 2')
            ui.label().bind_text_from(cell_ui_data, 'cnc_2')

    # Shows the live priority stack
    ui.label('Current Dispatch Queue Stack:').classes('mt-4 font-bold')
    ui.label().bind_text_from(cell_ui_data, 'queue', backward=lambda q: " -> ".join(q))

# Start NiceGUI on a background thread alongside your machine loops
ui.run(port=8080, dark=True, show=False)

