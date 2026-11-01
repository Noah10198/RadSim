"""VoxelResultViewer - non-modal 3D preview of one voxel quantity.

Shows the imported GDML geometry plus the interpolated, color-mapped scalar
field of one quantity (out_Box_<q>.csv) as a mostly-opaque volume (no per-voxel
boxes). The bottom toolbar mirrors the main-window VTK toolbar order
(Clip / Fit All / Ortho / X / Y / Z), with a field-opacity slider on the
right (default 90% = nearly solid). The corner orientation-axis marker sits in
the lower-right corner (same viewport / letter size as the trajectory viewer's
corner axes) and the colourbar occupies the upper-right corner.

CSV rows carry (iX, iY, iZ, value) with iZ varying fastest (Geant4 score
semantics). The physical grid is built from the voxel config center / half
(mm), the same convention the mac-builder run macros use, so the overlay sits
in the geometry's own coordinate frame (mm). The field is sampled on the cell
*boundary* lattice (nbin+1 points per axis at spacing 2h/n starting at
center-half, with the edge cell value copied onto both envelope faces) so the
coloured extent spans exactly center +/- half - no half-cell inset.

The Interpolate button picks the shading: off (default) = one flat colour per
cell (nearest), on = trilinear on an 8x refined copy of the same lattice. The
refinement matters: trilinear on the raw boundary lattice pins each sample on
the cell's *low* face, so a hot cell reads half a cell off-centre. Refining by
K first shrinks that bias to spacing/(2K) while keeping the block extents.

Hovering the volume reports the cell under the cursor. The pick is a ray march
on the *cell* lattice (independent of the shading), it starts at the clip
plane when Slice is on, and it returns the first cell that actually shows up
in the render - i.e. the face the user is looking at.
"""

import math
import os

from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QSlider, QButtonGroup, QWidget,
)
from vtkmodules.vtkRenderingCore import (
    vtkActor, vtkColorTransferFunction, vtkVolume, vtkVolumeProperty,
)
from vtkmodules.vtkCommonDataModel import vtkImageData, vtkPiecewiseFunction
from vtkmodules.vtkCommonCore import vtkDoubleArray
from vtkmodules.vtkRenderingVolume import vtkFixedPointVolumeRayCastMapper
from vtkmodules.vtkRenderingAnnotation import (
    vtkScalarBarActor,
)
import vtkmodules.vtkRenderingFreeType  # noqa: F401  (axis captions)

try:
    from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor
except ImportError:  # pragma: no cover
    from vtk.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor

from ui.vtk_widget import VtkWidget

try:  # trilinear mode refines the lattice with numpy (vtk already ships it)
    import numpy as np
    from vtkmodules.util.numpy_support import numpy_to_vtk
except ImportError:  # pragma: no cover - trilinear then falls back to raw data
    np = None
    numpy_to_vtk = None

_TYPE_UNITS = {  # colorbar unit fallback when the quantity carries none
    "energyDeposit": "MeV",
    "doseDeposit": "Gy",
    "trackLength": "cm",
    "hitCount": "count",
}


def _edge_boundary_lattice(values, nbin):
    """Resample per-cell data onto an exact-fill *boundary* lattice.

    Geant4 cell k on an axis of n cells occupies
    [center-half + k*s, center-half + (k+1)*s] with s = 2*half/n. Sampling at
    the n cell centres (origin = center-half + s/2) draws the volume only
    between the centres - a half-cell gap at every envelope face. Instead put
    one sample on every cell *boundary*: n+1 points at the same spacing s,
    starting at center-half, each holding the value of the cell immediately to
    its right (the rightmost point repeats the last cell's value). The image
    then spans exactly center +/- half, so the coloured extent fills the whole
    envelope with no inset and no overshoot.

    values: flat per-cell data, x fastest (vtk order), len nx*ny*nz.
    nbin:   (nx, ny, nz) cell counts.
    Returns flat boundary-lattice point data, x fastest, len (nx+1)*(ny+1)*(nz+1).
    """
    nx, ny, nz = nbin
    nx2, ny2, nz2 = nx + 1, ny + 1, nz + 1
    out = [0.0] * (nx2 * ny2 * nz2)
    for oz in range(nz2):
        src_z = nx * ny * min(oz, nz - 1)
        dst_z = nx2 * ny2 * oz
        for oy in range(ny2):
            src_row = src_z + nx * min(oy, ny - 1)
            dst_row = dst_z + nx2 * oy
            for ox in range(nx2):
                out[dst_row + ox] = values[src_row + min(ox, nx - 1)]
    return out


class VoxelFieldWidget(VtkWidget):
    """VtkWidget with a translucent scalar-volume overlay and a colorbar."""

    def __init__(self, parent=None):
        self._is_dark = True          # default VTK scene bg is dark
        self._volume = None
        self._colorbar = None
        self._image = None
        self._volume_mapper = None
        self._volume_prop = None
        self._field_range = None      # (vmin, vmax) of the scalar field
        self._unit = ""
        # Opacity in % of the *field volume*; 90 means alpha ~0.9 = nearly
        # opaque at the top of the colour ramp (the scale used by the bottom
        # toolbar slider, default 95%).
        self._opacity_pct = 95
        # Relative opacity shape (value fraction, alpha fraction). The alpha of
        # every point is scaled by _opacity_pct/100, so 90% keeps low field
        # values transparent while the hot core renders nearly solid.
        self._opacity_profile = ((0.00, 0.00), (0.02, 0.06), (0.12, 0.28),
                                 (0.40, 0.62), (1.00, 1.00))
        # Interpolate off = flat colour per cell (nearest). On = trilinear on
        # an 8x refined lattice, see _render_image().
        self._interp = False
        self._cell_shape = None       # (nx, ny, nz) *cell* counts, = dims-1
        self._cell_values = None      # flat per-sample scalars (x fastest)
        # Hover readout (cell under the cursor).
        self._tip = None
        self._tip_key = None
        self._tip_old_text = None
        self._dragging = False
        super().__init__(parent)
        self._install_hover_pick()

    # ── UI: toolbar subset (Slice / Ortho / Fit / X/Y/Z) ───────────────────
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self._vtk_interactor = QVTKRenderWindowInteractor(self)
        layout.addWidget(self._vtk_interactor, 1)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        # Order follows the main-window toolbar subset (Clip, Fit, Ortho,
        # then the X / Y / Z axis views) - all contiguous from the left.
        self._btn_clip = QPushButton("Clip")
        self._btn_clip.setCheckable(True)
        self._btn_clip.setToolTip("Cut geometry to reveal the field inside")
        self._btn_clip.clicked.connect(self._toggle_clip_panel)
        toolbar.addWidget(self._btn_clip, 1)

        # Shading mode: flat cell blocks vs smooth trilinear.
        self._btn_interp = QPushButton("Interpolate")
        self._btn_interp.setCheckable(True)
        self._btn_interp.setToolTip(
            "Trilinear shading instead of one flat colour per cell.\n"
            "The field is refined 8x first, so a hot cell stays centred on\n"
            "its own cell instead of drifting towards its low face.")
        self._btn_interp.clicked.connect(self._toggle_interp)
        toolbar.addWidget(self._btn_interp, 1)

        fit = QPushButton("Fit All")
        fit.setToolTip("Fit the whole scene")
        fit.clicked.connect(self._fit_all)
        toolbar.addWidget(fit, 1)

        self._btn_proj = QPushButton("Ortho")
        self._btn_proj.setCheckable(True)
        self._btn_proj.setToolTip("Toggle orthographic / perspective")
        self._btn_proj.clicked.connect(self._toggle_projection)
        toolbar.addWidget(self._btn_proj, 1)

        self._axis_group = QButtonGroup(self)
        self._axis_group.setExclusive(True)
        for label, axis in (("X", 0), ("Y", 1), ("Z", 2)):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setToolTip(f"View from +{label} axis")
            btn.clicked.connect(lambda _c, a=axis: self._set_axis_view(a))
            toolbar.addWidget(btn, 1)
            self._axis_group.addButton(btn)

        # Taller buttons; the equal stretch factors above make the left block
        # grow with the window instead of hugging the left edge.
        for w in (self._btn_clip, self._btn_interp, fit, self._btn_proj,
                  *self._axis_group.buttons()):
            w.setMinimumHeight(30)

        # Field-volume opacity (right side): 100% = fully solid, 90% = the
        # default "nearly opaque" look the result window opens with. The
        # trailing spacer matches the button weights (7 buttons) so the buttons
        # take about half of the window width.
        toolbar.addStretch(7)
        op_label = QLabel("Opacity")
        toolbar.addWidget(op_label)
        self._opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self._opacity_slider.setRange(10, 100)
        self._opacity_slider.setValue(self._opacity_pct)
        self._opacity_slider.setMinimumWidth(120)
        self._opacity_slider.setToolTip("Field volume opacity (higher = more solid)")
        self._opacity_slider.valueChanged.connect(self._on_opacity_changed)
        toolbar.addWidget(self._opacity_slider)
        self._opacity_label = QLabel(f"{self._opacity_pct}%")
        self._opacity_label.setMinimumWidth(34)
        toolbar.addWidget(self._opacity_label)

        layout.addLayout(toolbar)

        # slice (clip) control panel - reuses the base clip machinery
        self._clip_panel = QWidget()
        clip_row = QHBoxLayout(self._clip_panel)
        clip_row.setContentsMargins(6, 2, 6, 2)
        clip_row.setSpacing(6)

        self._clip_axis_cb = QComboBox()
        self._clip_axis_cb.addItems(["X-Axis", "Y-Axis", "Z-Axis"])
        self._clip_axis_cb.currentIndexChanged.connect(self._on_clip_changed)
        clip_row.addWidget(self._clip_axis_cb)

        self._clip_slider = QSlider(Qt.Orientation.Horizontal)
        self._clip_slider.setMinimumWidth(120)
        self._clip_slider.setRange(0, 1000)
        self._clip_slider.setValue(500)
        self._clip_slider.valueChanged.connect(self._on_clip_changed)
        clip_row.addWidget(self._clip_slider, 1)

        self._clip_label = QLabel("0.00")
        self._clip_label.setMinimumWidth(56)
        clip_row.addWidget(self._clip_label)

        reset = QPushButton("Reset")
        reset.clicked.connect(self._clip_reset)
        clip_row.addWidget(reset)

        self._clip_panel.setVisible(False)
        layout.addWidget(self._clip_panel)
        self._apply_toolbar_style(True)
        self._style_sliders()

    def _style_sliders(self):
        """Theme the Opacity / Clip sliders so they stay visible on the dark
        toolbar row (the base VtkWidget applies the same round-ball slider
        style automatically; this call keeps it in place right at build)."""
        dark = self._is_dark
        groove = "#3a3a4e" if dark else "#d8d8d8"
        fill = "#7a8bd0" if dark else "#4a6aa8"
        ss = f"""
        QSlider::groove:horizontal {{ height: 4px; background: {groove};
            border-radius: 2px; }}
        QSlider::sub-page:horizontal {{ background: {fill}; border-radius: 2px; }}
        QSlider::add-page:horizontal {{ background: {groove}; border-radius: 2px; }}
        QSlider::handle:horizontal {{ width: 14px; margin: -5px 0;
            background: {fill}; border-radius: 7px; }}
        """
        for s in (getattr(self, "_opacity_slider", None),
                  getattr(self, "_clip_slider", None)):
            if s is not None:
                s.setStyleSheet(ss)

    def set_geometry_ghost(self, on: bool = True, opacity: float = 0.14,
                           wireframe: bool = False):
        """Make the geometry a visual backdrop behind the colored field volume.

        wireframe=True draws only the mesh grid lines in one neutral colour (no
        filled faces, no per-material colours) - exactly the "纯网格线框" style.
        The plain ghost mode keeps faint translucent faces + light edge lines;
        off restores the solid surface rendering.
        """
        for a in self._gdml_actors:
            p = a.GetProperty()
            if on and wireframe:
                p.SetRepresentationToWireframe()
                p.SetColor(0.78, 0.82, 0.86)
                p.SetOpacity(1.0)
                # 2px: 1px hairline lines alias into scattered white dots while
                # rotating (MSAA is off); a slightly wider line rasterises to a
                # continuous stroke instead of breaking into points.
                p.SetLineWidth(2.0)
                p.SetAmbient(1.0)
                p.SetDiffuse(0.0)
                p.SetSpecular(0.0)
                p.SetEdgeVisibility(False)
            elif on:
                p.SetRepresentationToSurface()
                p.SetOpacity(opacity)
                p.SetEdgeVisibility(True)
                p.SetEdgeColor(0.75, 0.78, 0.82)
                p.SetAmbient(0.05)
                p.SetDiffuse(0.05)
            else:
                p.SetRepresentationToSurface()
                p.SetOpacity(1.0)
                p.SetEdgeVisibility(False)
                p.SetAmbient(0.20)
                p.SetDiffuse(0.75)
        self.render()

    # The Slice clip plane must also cut the voxel-field volume (see the base
    # VtkWidget volume-clip hooks).
    def _volume_clip_mapper(self):
        return getattr(self, "_volume_mapper", None)

    def clear_field(self):
        ren = self._scene.renderer if self._scene else None
        if ren is None:
            return
        if self._volume is not None:
            ren.RemoveVolume(self._volume)
            self._volume = None
        if self._colorbar is not None:
            ren.RemoveActor(self._colorbar)
            self._colorbar = None
        self._volume_mapper = None
        self._image = None
        self._cell_values = None
        self._cell_shape = None
        self._hide_tip()

    def set_field(self, values, shape, origin, spacing,
                  vmin, vmax, title, unit=""):
        """Render values as an interpolated translucent volume.

        shape=(nx,ny,nz) = sample counts per axis (the exact-fill boundary
        lattice: nbin+1 per axis); origin = mm position of the first sample,
        i.e. the low corner of the envelope (center-half); spacing = mm per
        sample; vmin/vmax = colour range.
        """
        nx, ny, nz = (int(shape[0]), int(shape[1]), int(shape[2]))
        total = nx * ny * nz
        if total == 0:
            return
        self.clear_field()
        self._unit = unit or _TYPE_UNITS.get(title, "")

        img = vtkImageData()
        img.SetDimensions(nx, ny, nz)
        img.SetSpacing(float(spacing[0]), float(spacing[1]), float(spacing[2]))
        img.SetOrigin(float(origin[0]), float(origin[1]), float(origin[2]))
        arr = vtkDoubleArray()
        arr.SetNumberOfComponents(1)
        arr.SetNumberOfTuples(total)
        for k in range(min(total, len(values))):
            arr.SetValue(k, float(values[k]))
        img.GetPointData().SetScalars(arr)
        self._image = img
        # Cell counts, not sample counts: dims = nbin+1, so the renderable
        # cell index range is 0..dims-2 and cell i covers sample i..i+1.
        self._cell_shape = (max(1, nx - 1), max(1, ny - 1), max(1, nz - 1))
        self._cell_values = [float(v) for v in values[:total]]

        if vmax <= vmin:
            vmax = vmin + 1.0

        ctf = vtkColorTransferFunction()
        stops = ((0.0, (0.10, 0.15, 0.70)),
                 (0.25, (0.10, 0.60, 0.90)),
                 (0.50, (0.10, 0.85, 0.55)),
                 (0.75, (0.95, 0.85, 0.15)),
                 (1.0, (0.90, 0.15, 0.10)))
        for frac, rgb in stops:
            ctf.AddRGBPoint(vmin + frac * (vmax - vmin), *rgb)

        mapper = vtkFixedPointVolumeRayCastMapper()
        mapper.SetInputData(self._render_image())
        prop = vtkVolumeProperty()
        self._apply_interp_to_prop(prop)
        prop.ShadeOff()
        prop.SetColor(ctf)
        self._volume_prop = prop
        self._field_range = (float(vmin), float(vmax))
        self._apply_field_opacity()
        avg = (abs(float(spacing[0])) + abs(float(spacing[1]))
               + abs(float(spacing[2]))) / 3.0
        if avg > 0:
            prop.SetScalarOpacityUnitDistance(avg)

        vol = vtkVolume()
        vol.SetMapper(mapper)
        vol.SetProperty(prop)
        self._scene.renderer.AddVolume(vol)
        self._volume = vol
        self._volume_mapper = mapper

        bar = vtkScalarBarActor()
        bar.SetLookupTable(ctf)
        bar.SetNumberOfLabels(6)
        bar.SetWidth(0.09)
        bar.SetHeight(0.42)
        # Upper right, clear of the lower-right corner axes (same layout the
        # trajectory viewer uses: colourbar top right, axes bottom right).
        bar.SetPosition(0.87, 0.52)
        label = title if not unit else f"{title}\n[{unit}]"
        bar.SetTitle(label)
        bar.SetLabelFormat("%.3g")
        bar.DrawTickLabelsOn()
        self._scene.renderer.AddActor(bar)
        self._colorbar = bar
        self._style_colorbar()

        self._refresh_bounds()
        if self._scene and self._scene.renderer:
            self._scene.renderer.ResetCamera()
        self.render()

    # ── bounds include the volume overlay ──
    def _refresh_bounds(self):
        ren = self._scene.renderer if self._scene else None
        if ren is None:
            return
        coll = ren.GetViewProps()
        b_all = [float('inf'), -float('inf')] * 3
        ok = False
        for i in range(coll.GetNumberOfItems()):
            prop = coll.GetItemAsObject(i)
            if prop is self._cube_axes:
                continue
            if not isinstance(prop, (vtkActor, vtkVolume)):
                continue
            b = prop.GetBounds()
            if not b:
                continue
            ok = True
            for k in range(6):
                if k % 2 == 0:
                    b_all[k] = min(b_all[k], b[k])
                else:
                    b_all[k] = max(b_all[k], b[k])
        if not (ok and all(abs(v) < 1e10 for v in b_all)):
            b_all = [-10, 10, -10, 10, -10, 10]
        else:
            for k in range(6):
                if b_all[k] in (float('inf'), -float('inf')):
                    b_all[k] = 0.0
        self._cube_axes.SetBounds(b_all)
        self._clip_bounds = b_all

    # ── shading mode: flat cells (nearest) / trilinear ────────────────────
    # Why the refinement: the lattice has one sample per cell *boundary*, and
    # a volume renderer treats every sample as the low corner of a voxel. Under
    # trilinear shading a cell's value therefore peaks on its low face, i.e.
    # half a cell short of the cell centre (measured: -0.506 cell). Refining
    # the same lattice K times with nearest first shrinks that bias to
    # spacing/(2K) (~0.06 cell at K=8) without moving the block extents.
    _INTERP_FACTOR = 8
    _INTERP_MAX_POINTS = 8_000_000   # refined lattice budget (memory)

    def _apply_interp_to_prop(self, prop):
        if prop is None:
            return
        if self._interp:
            prop.SetInterpolationTypeToLinear()
        else:
            prop.SetInterpolationTypeToNearest()

    def _render_image(self):
        """The vtkImageData handed to the volume mapper (raw or refined)."""
        raw = self._image
        if raw is None or not self._interp:
            return raw
        return self._refined_image(raw) or raw

    def _refined_image(self, raw):
        """K-times nearest refinement of the cell lattice, or None.

        np.repeat keeps every cell aligned to its own k samples and the extra
        edge sample (mode="edge") keeps dims = K*nbin+1, so origin/spacing and
        the cell -> voxel mapping are unchanged (no half-cell drift, unlike
        vtkImageResample, which resamples the samples' *centres*).
        """
        if np is None or numpy_to_vtk is None or not self._cell_values:
            return None
        nx, ny, nz = raw.GetDimensions()
        k = self._INTERP_FACTOR
        while k > 1 and (k * nx) * (k * ny) * (k * nz) > self._INTERP_MAX_POINTS:
            k -= 1
        if k <= 1:
            return None
        try:
            a = np.asarray(self._cell_values, dtype=np.float64)
            a = a.reshape(nz, ny, nx)
            # Drop the duplicated upper-face samples first: they sit on the
            # envelope and own no cell, so repeating them would grow the box
            # by one cell. After the repeat + one edge sample the refined
            # lattice is K*nbin+1 points -> exactly the same physical extent,
            # and refined voxel m covers cell m//K.
            a = a[:-1, :-1, :-1]
            for axis in (0, 1, 2):
                a = np.repeat(a, k, axis=axis)
            a = np.pad(a, ((0, 1), (0, 1), (0, 1)), mode="edge")
            sp = raw.GetSpacing()
            org = raw.GetOrigin()
            img = vtkImageData()
            img.SetDimensions(int(a.shape[2]), int(a.shape[1]), int(a.shape[0]))
            img.SetSpacing(sp[0] / k, sp[1] / k, sp[2] / k)
            img.SetOrigin(org[0], org[1], org[2])
            img.GetPointData().SetScalars(
                numpy_to_vtk(np.ascontiguousarray(a.ravel()), deep=1))
            return img
        except (ValueError, TypeError):  # pragma: no cover - shape mismatch
            return None

    def _toggle_interp(self, checked=False):
        """Interpolate button: swap the shading without rebuilding the scene."""
        self._interp = bool(self._btn_interp.isChecked())
        self._hide_tip()
        mapper = self._volume_mapper
        if mapper is not None:
            rendered = self._render_image()
            if rendered is not None:
                mapper.SetInputData(rendered)
            self._apply_interp_to_prop(self._volume_prop)
        self.render()

    # ── hover readout: cell under the cursor ───────────────────────────────
    def _install_hover_pick(self):
        iren = None
        try:
            iren = self._vtk_interactor.GetRenderWindow().GetInteractor()
        except AttributeError:  # pragma: no cover - widget not built yet
            return
        if iren is None:
            return
        iren.AddObserver("MouseMoveEvent", self._on_mouse_move)
        iren.AddObserver("LeaveEvent", self._on_leave)
        for ev in ("LeftButtonPressEvent", "MiddleButtonPressEvent",
                   "RightButtonPressEvent"):
            iren.AddObserver(ev, self._on_mouse_press)
        for ev in ("LeftButtonReleaseEvent", "MiddleButtonReleaseEvent",
                   "RightButtonReleaseEvent"):
            iren.AddObserver(ev, self._on_mouse_release)

    def _on_mouse_press(self, _obj=None, _evt=None):
        # Any drag (rotate / pan / zoom) hides the readout; picking resumes as
        # soon as the buttons are up again - see _buttons_down().
        self._hide_tip()

    def _on_mouse_release(self, _obj=None, _evt=None):
        self._dragging = False

    def _on_leave(self, _obj=None, _evt=None):
        self._dragging = False
        self._hide_tip()

    @staticmethod
    def _buttons_down():
        """True while a mouse button is held.

        Asked of Qt instead of latching press/release events: a release that
        is swallowed (drag ending outside the widget, a click that turns into
        a camera move) used to leave the viewer convinced a button was still
        down, which killed the readout for the rest of the session.
        """
        return QApplication.mouseButtons() != Qt.MouseButton.NoButton

    def _on_mouse_move(self, obj=None, _evt=None):
        if self._image is None or self._volume is None:
            return
        if self._buttons_down():
            self._dragging = True
            self._hide_tip()
            return
        try:
            x, y = obj.GetEventPosition()
        except (AttributeError, TypeError):
            return
        hit = self._pick(x, y)
        if hit is None:
            self._hide_tip()
            return
        i, j, k, v = hit
        lab = self._tip_label()
        text = self._tip_text(i, j, k, v)
        if (i, j, k) != self._tip_key or text != self._tip_old_text:
            self._tip_key = (i, j, k)
            self._tip_old_text = text
            lab.setText(text)
            lab.adjustSize()
        self._place_tip(lab, x, y)
        # A VTK render repaints straight onto the widget's native window and
        # wipes whatever Qt painted there, so the tip is a real top-level
        # tooltip window (see _tip_label) and is re-shown on every move.
        lab.show()
        lab.raise_()

    def _tip_label(self):
        if self._tip is None:
            # ToolTip (a top-level window, not a child widget): VTK renders
            # OpenGL straight into the interactor's native window, which
            # erases child-widget pixels on every camera move or clip change.
            lab = QLabel(self._vtk_interactor, Qt.WindowType.ToolTip)
            lab.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                             True)
            lab.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating,
                             True)
            lab.setStyleSheet(
                "QLabel { background: rgba(18, 18, 26, 232); color: #f2f2f7;"
                " border: 1px solid #6a6a86; border-radius: 4px;"
                " padding: 4px 7px; font-size: 12px; }")
            lab.hide()
            self._tip = lab
        return self._tip

    def _tip_text(self, i, j, k, v):
        sp = self._image.GetSpacing()
        org = self._image.GetOrigin()
        cx = org[0] + (i + 0.5) * sp[0]
        cy = org[1] + (j + 0.5) * sp[1]
        cz = org[2] + (k + 0.5) * sp[2]
        unit = f" {self._unit}" if self._unit else ""
        return (f"cell ({i}, {j}, {k})\n"
                f"{v:.4g}{unit}\n"
                f"x {cx:.2f}  y {cy:.2f}  z {cz:.2f} mm")

    def _hide_tip(self):
        self._tip_key = None
        self._tip_old_text = None
        if self._tip is not None and self._tip.isVisible():
            self._tip.hide()

    def _place_tip(self, lab, x, y):
        iren = self._vtk_interactor
        rw = iren.GetRenderWindow()
        w_px, h_px = rw.GetSize()
        if w_px <= 0 or h_px <= 0:
            return
        # VTK display coords are device pixels with a bottom-left origin; the
        # tooltip wants global screen coords with a top-left origin.
        sx = iren.width() / float(w_px)
        sy = iren.height() / float(h_px)
        qx = int(x * sx) + 16
        qy = int((h_px - y) * sy) + 16
        qx = max(0, min(qx, iren.width() - lab.width() - 2))
        qy = max(0, min(qy, iren.height() - lab.height() - 2))
        lab.move(iren.mapToGlobal(QPoint(qx, qy)))

    def _pick(self, x, y):
        """Cell under display point (x, y) -> (i, j, k, value) or None.

        Marches the camera ray through the *cell* lattice (same grid the
        renderer uses, independent of the Interpolate setting), starting at
        the Slice clip plane when it is active, and stops at the first cell
        the render actually shows - the face the user is looking at.
        """
        img = self._image
        ren = self._scene.renderer if self._scene else None
        if img is None or ren is None or self._cell_values is None:
            return None
        near = self._display_to_world(ren, x, y, 0.0)
        far = self._display_to_world(ren, x, y, 1.0)
        dx, dy, dz = (far[0] - near[0], far[1] - near[1], far[2] - near[2])
        norm = math.sqrt(dx * dx + dy * dy + dz * dz)
        if norm <= 0:
            return None
        d = (dx / norm, dy / norm, dz / norm)
        t0, t1 = self._ray_box(near, d, img.GetBounds())
        if t1 <= t0:
            return None
        span = self._clip_entry(near, d, t0, t1)
        if span is None:
            return None
        t0, t1 = span

        sp = img.GetSpacing()
        org = img.GetOrigin()
        nx, ny, nz = img.GetDimensions()
        ncx, ncy, ncz = self._cell_shape
        step = 0.5 * min(abs(sp[0]), abs(sp[1]), abs(sp[2]))
        if step <= 0:
            return None
        nstep = int((t1 - t0) / step) + 1
        if nstep > 4096:                 # very large box: keep the UI responsive
            step = (t1 - t0) / 4096.0
            nstep = 4096
        vals = self._cell_values
        pw = None
        if self._volume_prop is not None:
            pw = self._volume_prop.GetScalarOpacity()
        first = None
        t = t0 + 1e-6 * step
        for _ in range(nstep):
            px = near[0] + d[0] * t
            py = near[1] + d[1] * t
            pz = near[2] + d[2] * t
            i = int(math.floor((px - org[0]) / sp[0]))
            j = int(math.floor((py - org[1]) / sp[1]))
            k = int(math.floor((pz - org[2]) / sp[2]))
            i = min(max(i, 0), ncx - 1)
            j = min(max(j, 0), ncy - 1)
            k = min(max(k, 0), ncz - 1)
            v = vals[i + nx * (j + ny * k)]
            if first is None:
                first = (i, j, k, v)
            # Skip cells that render as (almost) nothing: the eye sees the
            # first one with real opacity, not the empty slab in front of it.
            if pw is None or pw.GetValue(v) >= 0.02:
                return (i, j, k, v)
            t += step
        return first

    def _clip_entry(self, o, d, t0, t1):
        """Tighten the ray interval by the active Slice plane.

        Returns None when nothing survives, otherwise (t0, t1). VTK keeps the
        half-space where the plane's implicit function is positive, which is
        the side its normal points to.
        """
        plane = getattr(self, "_clip_plane", None)
        if not getattr(self, "_clip_active", False) or plane is None:
            return (t0, t1)
        if not getattr(self, "_clip_bounds", None):
            return (t0, t1)
        o0 = plane.GetOrigin()
        nr = plane.GetNormal()
        den = d[0] * nr[0] + d[1] * nr[1] + d[2] * nr[2]
        f0 = ((o[0] - o0[0]) * nr[0] + (o[1] - o0[1]) * nr[1]
              + (o[2] - o0[2]) * nr[2])
        if abs(den) < 1e-12:
            return None if f0 < 0 else (t0, t1)
        tp = -f0 / den
        if den > 0:          # f grows along the ray: keep t >= tp
            t0 = max(t0, tp)
        else:                # keep t <= tp
            t1 = min(t1, tp)
        if t1 <= t0:
            return None
        return (t0, t1)

    @staticmethod
    def _ray_box(o, d, b):
        """Slab test against vtkImageData bounds -> (t_enter, t_exit)."""
        t0, t1 = -1e30, 1e30
        for a in range(3):
            lo, hi = b[2 * a], b[2 * a + 1]
            if abs(d[a]) < 1e-12:
                if o[a] < lo or o[a] > hi:
                    return (1.0, 0.0)
                continue
            ta = (lo - o[a]) / d[a]
            tb = (hi - o[a]) / d[a]
            if ta > tb:
                ta, tb = tb, ta
            t0 = max(t0, ta)
            t1 = min(t1, tb)
        return (t0, t1)

    @staticmethod
    def _display_to_world(ren, x, y, z):
        ren.SetDisplayPoint(float(x), float(y), float(z))
        ren.DisplayToWorld()
        p = ren.GetWorldPoint()
        w = p[3] if abs(p[3]) > 1e-12 else 1.0
        return (p[0] / w, p[1] / w, p[2] / w)

    # ── field-volume opacity ──────────────────────────────────────────────
    def _on_opacity_changed(self, value: int):
        """Slider: % of the opacity ramp maximum (100 = fully solid)."""
        self._opacity_pct = value
        if self._opacity_label is not None:
            self._opacity_label.setText(f"{value}%")
        if self._volume_prop is not None and self._field_range is not None:
            self._apply_field_opacity()
            self.render()

    def _apply_field_opacity(self):
        """(Re)build the scalar-opacity function from the stored field range
        and the current slider %. 90% -> peak alpha 0.90: nearly opaque, so
        the volume reads as solid while weak tails stay transparent."""
        prop = self._volume_prop
        if prop is None or self._field_range is None:
            return
        vmin, vmax = self._field_range
        if vmax <= vmin:
            vmax = vmin + 1.0
        f = self._opacity_pct / 100.0
        pw = vtkPiecewiseFunction()
        for frac, shape in self._opacity_profile:
            alpha = max(0.0, min(1.0, shape * f))
            pw.AddPoint(vmin + frac * (vmax - vmin), alpha)
        prop.SetScalarOpacity(pw)

    # ── colorbar typography ───────────────────────────────────────────────
    def _style_colorbar(self):
        """Colourbar text: inverted against the renderer background, upright
        (no italics), about the size of the window text instead of VTK's
        larger default."""
        bar = self._colorbar
        if bar is None:
            return
        txt = (0.92, 0.92, 0.95) if self._is_dark else (0.10, 0.10, 0.14)
        for tp in (bar.GetLabelTextProperty(), bar.GetTitleTextProperty()):
            tp.SetColor(*txt)
            tp.SetShadow(0)
            tp.ItalicOff()
            tp.BoldOff()
        # Tick numbers: readable but still quieter than the title above them.
        bar.GetLabelTextProperty().SetFontSize(12)
        # Quantity name gets the emphasis via bold + one step larger. Kept
        # close to the trajectory colourbar so both viewers read consistently.
        bar.GetTitleTextProperty().SetFontSize(13)
        bar.GetTitleTextProperty().BoldOn()
        bar.SetVerticalTitleSeparation(14)
        # text on the bar, no extra box/frame around it
        bar.DrawFrameOff()
        bar.DrawBackgroundOff()

    def set_dark_theme(self, is_dark: bool):
        self._is_dark = is_dark
        super().set_dark_theme(is_dark)
        self._style_sliders()
        self._style_colorbar()
        self.render()


class VoxelResultViewer(QDialog):
    """Non-modal preview window for one voxel quantity."""

    def __init__(self, title: str, root_node, vcfg: dict, csv_path: str,
                 quantity: dict, dark: bool = False, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1000, 780)
        # Delete-on-close: the legacy QVTKRenderWindowInteractor owns a native
        # window + GL context. Keeping the hidden dialog cached (WA_DeleteOnClose
        # False) and re-showing it later hits a stale HWND/HDC and spams
        # "wglMakeCurrent failed" in vtkWin32OpenGLRenderWindow. Closing now
        # destroys the VTK window, so the next open builds a fresh one.
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._dark = dark
        self._quantity = quantity or {}
        # Snapshot taken at load time; refresh_if_changed() uses it to detect
        # that the task was re-run and the CSV (and/or voxel config) changed.
        self._vcfg = vcfg
        self._csv_path = csv_path
        self._csv_stamp = self._file_stamp(csv_path)
        self._view = VoxelFieldWidget(self)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        # 0 spacing so the path bar sits flush against the 3D area: with any
        # gap the plain (unthemed) QDialog background showed through as a
        # white horizontal band in dark mode.
        lay.setSpacing(0)
        self._status = QLabel("Loading voxel result ...")
        self._status.setContentsMargins(8, 4, 8, 4)
        lay.addWidget(self._status)
        lay.addWidget(self._view, 1)
        self.set_dark_theme(dark)

        if root_node is not None:
            self._view.build_scene(root_node)
            self._view.set_geometry_ghost(True, wireframe=True)
        else:
            self._status.setText("No GDML geometry imported - field only.")

        ok = self._load_and_show_field(vcfg, csv_path)
        if not ok:
            self._status.setText(
                f"Could not read voxel output:\n{csv_path}\n\n"
                "Check that the file exists and matches the voxel config binning.")

    # ── refresh after a re-run ──
    @staticmethod
    def _file_stamp(path: str):
        """(mtime_ns, size) identity of a CSV. Re-runs are detected even when
        the file is rewritten inside the same filesystem timestamp tick."""
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def refresh_if_changed(self, vcfg: dict, csv_path: str) -> bool:
        """Reload the field in place when the CSV or the voxel config changed
        since this window was built.

        Re-running a task overwrites out_Box_*.csv in the same run directory,
        so a preview opened before the re-run would otherwise keep showing the
        previous run's field. Returns True when a reload actually happened.
        """
        if (csv_path == self._csv_path and vcfg == self._vcfg
                and self._file_stamp(csv_path) == self._csv_stamp):
            return False
        self._vcfg = vcfg
        self._csv_path = csv_path
        self._status.setText("Reloading voxel result ...")
        ok = self._load_and_show_field(vcfg, csv_path)
        if ok:
            self._csv_stamp = self._file_stamp(csv_path)
        else:
            self._status.setText(
                f"Could not read voxel output:\n{csv_path}\n\n"
                "Check that the file exists and matches the voxel config binning.")
        return ok

    # ── data loading ──
    def _load_and_show_field(self, vcfg: dict, csv_path: str) -> bool:
        try:
            half = [float(x) for x in vcfg.get("half", [])][:3]
            center = [float(x) for x in vcfg.get("center", [])][:3]
            nbin = [int(x) for x in vcfg.get("nbin", [])][:3]
        except (TypeError, ValueError):
            return False
        if len(half) != 3 or len(center) != 3 or len(nbin) != 3:
            return False
        if any(n <= 0 for n in nbin):
            return False
        nx, ny, nz = nbin

        # read csv rows (iX,iY,iZ,value[,val2,entry])
        vals = [0.0] * (nx * ny * nz)
        vmax = 0.0
        rows = 0
        try:
            with open(csv_path, "r", encoding="utf-8", errors="replace") as fh:
                for raw in fh:
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split(",")
                    if len(parts) < 4:
                        continue
                    ix = int(parts[0].strip())
                    iy = int(parts[1].strip())
                    iz = int(parts[2].strip())
                    if not (0 <= ix < nx and 0 <= iy < ny and 0 <= iz < nz):
                        continue
                    v = float(parts[3].strip())
                    idx = ix + nx * (iy + ny * iz)  # x fastest (vtk order)
                    vals[idx] = v
                    if v > vmax:
                        vmax = v
                    rows += 1
        except (OSError, ValueError) as exc:
            self._status.setText(f"Read error: {exc}")
            return False
        if rows == 0:
            return False

        # Field grid = the exact-fill boundary lattice: one sample per cell
        # boundary, dims = nbin+1 per axis, origin = the envelope's low corner
        # (center-half). The coloured extent then covers center +/- half
        # exactly - no half-cell inset (cell-centre sampling) nor overshoot.
        spacing = [2.0 * half[i] / nbin[i] for i in range(3)]
        origin = [center[i] - half[i] for i in range(3)]
        grid = _edge_boundary_lattice(vals, nbin)
        grid_shape = [n + 1 for n in nbin]

        qtype = str(self._quantity.get("type") or "")
        self._view.set_field(
            grid, grid_shape, origin, spacing, 0.0, vmax,
            title=qtype or "quantity", unit=_TYPE_UNITS.get(qtype, ""))
        # Re-apply the clip plane to the just-created volume mapper if the
        # Slice tool is already active.
        if getattr(self._view, "_clip_active", False):
            self._view._sync_clip_plane()
        self._status.setText(
            f"{csv_path}  |  {nx} x {ny} x {nz} cells  |  max = {vmax:.4g}")
        return True

    # ── theme ──
    def set_dark_theme(self, dark: bool):
        self._dark = dark
        bg = "#1a1a24" if dark else "#f2f2f2"
        fg = "#e0e0e0" if dark else "#222222"
        line = "#33334a" if dark else "#c8c8d0"
        # Paint every not-covered strip of the dialog (toolbar row gaps,
        # edges) with the theme colour instead of the unthemed light default.
        # A palette (not a stylesheet) is used so Qt's style engine is never
        # activated over the native VTK child window (see vtk_view_window).
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Window, QColor(bg))
        self.setPalette(pal)
        self.setAutoFillBackground(True)
        self._status.setStyleSheet(
            f"background:{bg}; color:{fg}; font-size:12px;"
            f"border-bottom:1px solid {line};")
        if hasattr(self, "_view"):
            self._view.set_dark_theme(dark)
            self._view.set_geometry_ghost(True, wireframe=True)

    def closeEvent(self, event):
        # Release the VTK GL context while the widget is still alive. If this
        # dialog outlives the main window (user closes the main window first)
        # and no cleanup runs, the legacy QVTKRenderWindowInteractor keeps a
        # render loop on a destroyed HDC and spams
        # "vtkWin32OpenGLRenderWindow: wglMakeCurrent failed".
        try:
            self._view.cleanup()
        except Exception:
            pass
        super().closeEvent(event)
