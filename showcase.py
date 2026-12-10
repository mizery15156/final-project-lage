import sys
from pathlib import Path

try:
    import open3d as o3d
except ImportError:
    sys.exit("open3d is not installed. Run: pip install -r requirements-desktop.txt (needs Python 3.12 or older)")

BASE_DIR = Path(__file__).resolve().parent / "static" / "models"

# 1. Define paths for both models
MODEL_1 = BASE_DIR / "tickleballs.glb"
MODEL_2 = BASE_DIR / "your_second_model.glb"  # <-- Change to your second filename

for m in (MODEL_1, MODEL_2):
    if not m.is_file():
        sys.exit(f"Model not found: {m}")

# 2. Load both models
model_1 = o3d.io.read_triangle_model(str(MODEL_1))
model_2 = o3d.io.read_triangle_model(str(MODEL_2))

# 3. Shift the second model to the right so they don't overlap
# Adjust the '15.0' value depending on how wide your 3D models are
for mesh_info in model_2.meshes:
    mesh_info.mesh.translate((15.0, 0.0, 0.0))

# 4. Pass both models as a list to the viewer
o3d.visualization.draw(
    [
        {"name": "Tickleballs Court", "geometry": model_1},
        {"name": "Second Model", "geometry": model_2},
    ],
    bg_color=(0.1, 0.1, 0.1, 1.0),
    show_skybox=False,
    ibl_intensity=15000,
)
