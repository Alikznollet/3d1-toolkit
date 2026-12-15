from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass
import bpy
import bmesh
from mathutils import Vector

UV_EPS = 1e-4
WELD_EPS_SQ = 1e-10
HOVER_PIXEL_RADIUS = 16.0


@dataclass
class UVIsland:
    obj: bpy.types.Object
    faces: list[bmesh.types.BMFace]
    min_u: float
    min_v: float
    max_u: float
    max_v: float
    centroid: Vector
    loop_count: int
    signature: tuple[tuple[int, int], ...]

    @property
    def is_in_unit_square(self) -> bool:
        return (
            self.min_u >= -UV_EPS
            and self.max_u <= 1.0 + UV_EPS
            and self.min_v >= -UV_EPS
            and self.max_v <= 1.0 + UV_EPS
        )

    @property
    def area_2d(self) -> float:
        return max(0.0, self.max_u - self.min_u) * max(0.0, self.max_v - self.min_v)


# ---------------------------------------------------------------------------
# Blender 4.2+ / 5.0+ UV Selection Compatibility Helpers
# ---------------------------------------------------------------------------

def _is_loop_uv_selected(loop: bmesh.types.BMLoop, uv_layer) -> bool:
    if hasattr(loop, "uv_select_vert"):
        return bool(loop.uv_select_vert)
    return bool(loop[uv_layer].select)


def _set_loop_uv_selected(loop: bmesh.types.BMLoop, uv_layer, state: bool) -> None:
    if hasattr(loop, "uv_select_vert"):
        loop.uv_select_vert = state
        if hasattr(loop, "uv_select_edge"):
            loop.uv_select_edge = state
    else:
        luv = loop[uv_layer]
        luv.select = state
        if hasattr(luv, "select_edge"):
            luv.select_edge = state


def _set_face_uv_selected(face: bmesh.types.BMFace, uv_layer, state: bool) -> None:
    if hasattr(face, "uv_select_face"):
        face.uv_select_face = state
    if hasattr(face, "uv_select"):
        face.uv_select = state
    for loop in face.loops:
        _set_loop_uv_selected(loop, uv_layer, state)


def _deselect_all_uvs(bmeshes: dict[bpy.types.Object, bmesh.types.BMesh]) -> None:
    for bm in bmeshes.values():
        uv_layer = bm.loops.layers.uv.active
        if not uv_layer:
            continue
        for face in bm.faces:
            _set_face_uv_selected(face, uv_layer, False)


def _flush_all_edit_meshes(bmeshes: dict[bpy.types.Object, bmesh.types.BMesh]) -> None:
    for obj in bmeshes:
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)


# ---------------------------------------------------------------------------
# UV Island Extraction & Geometry Helpers
# ---------------------------------------------------------------------------

def _collect_uv_islands(
    context: bpy.types.Context,
) -> tuple[dict[bpy.types.Object, bmesh.types.BMesh], list[UVIsland], set[int]]:
    """
    Collect all visible UV islands across all mesh objects in Edit Mode.
    Returns (bmeshes_by_obj, all_islands, selected_island_ids).
    """
    use_sync = context.scene.tool_settings.use_uv_select_sync
    bmeshes: dict[bpy.types.Object, bmesh.types.BMesh] = {}
    islands: list[UVIsland] = []
    selected_island_ids: set[int] = set()

    for obj in context.objects_in_mode_unique_data:
        if obj.type != "MESH" or not obj.data:
            continue

        bm = bmesh.from_edit_mesh(obj.data)
        uv_layer = bm.loops.layers.uv.active
        if not uv_layer:
            continue

        bmeshes[obj] = bm
        bm.faces.ensure_lookup_table()

        visible_faces = {
            f for f in bm.faces if not f.hide and (use_sync or f.select)
        }
        visited: set[bmesh.types.BMFace] = set()

        for seed_face in visible_faces:
            if seed_face in visited:
                continue

            island_faces: list[bmesh.types.BMFace] = []
            queue = deque([seed_face])
            visited.add(seed_face)

            while queue:
                face = queue.popleft()
                island_faces.append(face)

                for loop in face.loops:
                    v_a = loop.vert
                    v_b = loop.link_loop_next.vert
                    uv_a = loop[uv_layer].uv
                    uv_b = loop.link_loop_next[uv_layer].uv

                    for linked_loop in loop.edge.link_loops:
                        other_face = linked_loop.face
                        if other_face not in visible_faces or other_face in visited:
                            continue

                        # Verify shared vertices have welded UVs across this edge
                        other_uv_a = None
                        other_uv_b = None
                        for ol in other_face.loops:
                            if ol.vert == v_a:
                                other_uv_a = ol[uv_layer].uv
                            elif ol.vert == v_b:
                                other_uv_b = ol[uv_layer].uv

                        if (
                            other_uv_a is not None
                            and other_uv_b is not None
                            and (uv_a - other_uv_a).length_squared <= WELD_EPS_SQ
                            and (uv_b - other_uv_b).length_squared <= WELD_EPS_SQ
                        ):
                            visited.add(other_face)
                            queue.append(other_face)

            min_u = float("inf")
            min_v = float("inf")
            max_u = float("-inf")
            max_v = float("-inf")
            uv_sum = Vector((0.0, 0.0))
            loop_count = 0
            raw_uvs: list[Vector] = []
            is_selected = False

            for face in island_faces:
                if use_sync and face.select:
                    is_selected = True
                for loop in face.loops:
                    uv = loop[uv_layer].uv
                    raw_uvs.append(uv.copy())
                    min_u = min(min_u, uv.x)
                    min_v = min(min_v, uv.y)
                    max_u = max(max_u, uv.x)
                    max_v = max(max_v, uv.y)
                    uv_sum += uv
                    loop_count += 1
                    if not use_sync and _is_loop_uv_selected(loop, uv_layer):
                        is_selected = True

            centroid = uv_sum / max(1, loop_count)
            signature = tuple(
                sorted(
                    (
                        round((uv.x - min_u) / UV_EPS),
                        round((uv.y - min_v) / UV_EPS),
                    )
                    for uv in raw_uvs
                )
            )

            island = UVIsland(
                obj=obj,
                faces=island_faces,
                min_u=min_u,
                min_v=min_v,
                max_u=max_u,
                max_v=max_v,
                centroid=centroid,
                loop_count=loop_count,
                signature=signature,
            )
            islands.append(island)
            if is_selected:
                selected_island_ids.add(id(island))

    return bmeshes, islands, selected_island_ids


def _get_image_editor_override(context: bpy.types.Context):
    """Ensure UV operators have a valid IMAGE_EDITOR area/region context."""
    if context.area and context.area.type == "IMAGE_EDITOR":
        return nullcontext()

    if context.window and context.window.screen:
        for area in context.window.screen.areas:
            if area.type == "IMAGE_EDITOR":
                region = next((r for r in area.regions if r.type == "WINDOW"), None)
                if region:
                    return context.temp_override(area=area, region=region)
                return context.temp_override(area=area)

    return nullcontext()


def _point_in_poly_2d(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    n = len(poly)
    if n < 3:
        return False
    inside = False
    x1, y1 = poly[-1]
    for x2, y2 in poly:
        if ((y2 > py) != (y1 > py)) and (
            px < (x1 - x2) * (py - y2) / (y1 - y2 + 1e-30) + x2
        ):
            inside = not inside
        x1, y1 = x2, y2
    return inside


def _dist_to_segment_sq(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    dx = bx - ax
    dy = by - ay
    len_sq = dx * dx + dy * dy
    if len_sq == 0.0:
        return (px - ax) ** 2 + (py - ay) ** 2
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return (px - proj_x) ** 2 + (py - proj_y) ** 2


def _find_island_at_cursor(
    context: bpy.types.Context,
    event: bpy.types.Event,
    bmeshes: dict[bpy.types.Object, bmesh.types.BMesh],
    islands: list[UVIsland],
) -> UVIsland | None:
    """Return the UV island directly under the mouse cursor in the UV Editor."""
    region = context.region
    if not region or not hasattr(region, "view2d"):
        return None

    mx = float(event.mouse_region_x)
    my = float(event.mouse_region_y)
    uv_x, uv_y = region.view2d.region_to_view(mx, my)

    # 1. Exact 2D polygon hit test
    for island in islands:
        if not (
            island.min_u - UV_EPS <= uv_x <= island.max_u + UV_EPS
            and island.min_v - UV_EPS <= uv_y <= island.max_v + UV_EPS
        ):
            continue

        bm = bmeshes[island.obj]
        uv_layer = bm.loops.layers.uv.active
        for face in island.faces:
            poly = [(l[uv_layer].uv.x, l[uv_layer].uv.y) for l in face.loops]
            if _point_in_poly_2d(uv_x, uv_y, poly):
                return island

    # 2. Screen-space proximity fallback (for thin edges / seams)
    best_island: UVIsland | None = None
    best_dist_sq = HOVER_PIXEL_RADIUS * HOVER_PIXEL_RADIUS

    for island in islands:
        bm = bmeshes[island.obj]
        uv_layer = bm.loops.layers.uv.active
        for face in island.faces:
            loops = face.loops
            for i, loop in enumerate(loops):
                uv1 = loop[uv_layer].uv
                uv2 = loops[(i + 1) % len(loops)][uv_layer].uv
                sx1, sy1 = region.view2d.view_to_region(uv1.x, uv1.y, clip=False)
                sx2, sy2 = region.view2d.view_to_region(uv2.x, uv2.y, clip=False)
                d_sq = _dist_to_segment_sq(mx, my, sx1, sy1, sx2, sy2)
                if d_sq <= best_dist_sq:
                    best_dist_sq = d_sq
                    best_island = island

    return best_island


def _islands_are_stacked_pair(a: UVIsland, b: UVIsland) -> bool:
    """
    Check if two UV islands are stacked copies (either directly overlapping or
    stacked onto a master and shifted by an integer X tile offset such as +1.0).
    """
    if len(a.faces) != len(b.faces) or a.loop_count != b.loop_count:
        return False
    if a.signature != b.signature:
        return False

    du = b.min_u - a.min_u
    dv = b.min_v - a.min_v

    # Same V row and integer X shift (covers 0.0 overlap as well as G X ±1, ±2, ...)
    if abs(dv) <= UV_EPS and abs(du - round(du)) <= UV_EPS:
        return True

    return False


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

class DAE_OT_UVStackAndOffset(bpy.types.Operator):
    bl_idname = "dae.uv_stack_and_offset"
    bl_label = "Stack & Offset UVs (+1 X)"
    bl_description = (
        "Copy UVs from the selected master island in 0-1 space, paste onto other "
        "selected islands to stack them, and shift the duplicates by +1 on X"
    )
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        return context.mode == "EDIT_MESH" and context.active_object is not None

    def execute(self, context: bpy.types.Context):
        bmeshes, islands, selected_ids = _collect_uv_islands(context)
        selected_islands = [isl for isl in islands if id(isl) in selected_ids]

        if not selected_islands:
            self.report({"WARNING"}, "No UV islands selected.")
            return {"CANCELLED"}

        unit_square_islands = [isl for isl in selected_islands if isl.is_in_unit_square]
        if not unit_square_islands:
            self.report(
                {"WARNING"},
                "No selected UV island found inside the 0-1 UV space.",
            )
            return {"CANCELLED"}

        # Pick master island (prefer active face's island if inside 0-1, else largest)
        master_island = None
        for isl in unit_square_islands:
            bm = bmeshes[isl.obj]
            if bm.faces.active in isl.faces:
                master_island = isl
                break
        if master_island is None:
            master_island = max(unit_square_islands, key=lambda isl: isl.area_2d)

        target_islands = [isl for isl in selected_islands if isl is not master_island]
        if not target_islands:
            self.report(
                {"WARNING"},
                "Select at least one additional UV island to stack onto the master island.",
            )
            return {"CANCELLED"}

        tool_settings = context.scene.tool_settings
        prev_sync = tool_settings.use_uv_select_sync

        # Preserve 3D face selections and temporarily disable UV sync so all
        # selected islands stay visible in the UV Editor during individual paste calls
        orig_face_selection: dict[bpy.types.Object, list[bool]] = {}
        for obj, bm in bmeshes.items():
            orig_face_selection[obj] = [f.select for f in bm.faces]
            if prev_sync:
                for f in bm.faces:
                    f.select = False

        if prev_sync:
            for isl in selected_islands:
                for f in isl.faces:
                    f.select = True
            tool_settings.use_uv_select_sync = False

        pasted_islands: list[UVIsland] = []
        failed_count = 0

        with _get_image_editor_override(context):
            # 1. Select only the master island and run Blender's UV > Copy UVs
            _deselect_all_uvs(bmeshes)
            master_bm = bmeshes[master_island.obj]
            master_uv = master_bm.loops.layers.uv.active
            for face in master_island.faces:
                _set_face_uv_selected(face, master_uv, True)
            _flush_all_edit_meshes(bmeshes)

            try:
                bpy.ops.uv.copy()
            except RuntimeError as exc:
                tool_settings.use_uv_select_sync = prev_sync
                for obj, bm in bmeshes.items():
                    for f, was_sel in zip(bm.faces, orig_face_selection[obj]):
                        f.select = was_sel
                _flush_all_edit_meshes(bmeshes)
                self.report({"WARNING"}, f"Could not copy master UVs: {exc}")
                return {"CANCELLED"}

            # 2. For each other selected island: select it, run UV > Paste UVs,
            #    and shift the stacked island by +1.0 on X (G X 1)
            for target in target_islands:
                _deselect_all_uvs(bmeshes)
                target_bm = bmeshes[target.obj]
                target_uv = target_bm.loops.layers.uv.active
                for face in target.faces:
                    _set_face_uv_selected(face, target_uv, True)
                _flush_all_edit_meshes(bmeshes)

                try:
                    bpy.ops.uv.paste()
                except RuntimeError:
                    failed_count += 1
                    continue

                # Refresh UV layer reference after operator execution and move G X 1
                target_bm = bmesh.from_edit_mesh(target.obj.data)
                bmeshes[target.obj] = target_bm
                target_uv = target_bm.loops.layers.uv.active
                for face in target.faces:
                    for loop in face.loops:
                        loop[target_uv].uv.x += 1.0

                pasted_islands.append(target)

        # 3. Restore UV sync / 3D selection and leave the stacked+offset islands selected
        for obj, bm in bmeshes.items():
            for f, was_sel in zip(bm.faces, orig_face_selection[obj]):
                f.select = was_sel

        tool_settings.use_uv_select_sync = prev_sync

        if prev_sync:
            for bm in bmeshes.values():
                for v in bm.verts:
                    v.select = False
                for e in bm.edges:
                    e.select = False
                for f in bm.faces:
                    f.select = False
            for isl in pasted_islands:
                for f in isl.faces:
                    f.select = True
            for bm in bmeshes.values():
                bm.select_flush_mode()
        else:
            _deselect_all_uvs(bmeshes)
            for isl in pasted_islands:
                bm = bmeshes[isl.obj]
                uv_layer = bm.loops.layers.uv.active
                for face in isl.faces:
                    _set_face_uv_selected(face, uv_layer, True)

        _flush_all_edit_meshes(bmeshes)

        if failed_count > 0:
            self.report(
                {"WARNING"},
                f"Stacked & offset {len(pasted_islands)} island(s); "
                f"skipped {failed_count} island(s) with mismatched topology.",
            )
        else:
            self.report(
                {"INFO"},
                f"Stacked and offset {len(pasted_islands)} UV island(s) (+1.0 X).",
            )
        return {"FINISHED"}


class DAE_OT_SelectUVStackGroup(bpy.types.Operator):
    bl_idname = "dae.select_uv_stack_group"
    bl_label = "Select Master & Stacked UVs"
    bl_description = (
        "Hover over any UV island to select it along with its master and all "
        "stacked duplicate UV islands"
    )
    bl_options = {"REGISTER", "UNDO"}

    extend: bpy.props.BoolProperty(
        name="Extend Selection",
        default=False,
        options={"SKIP_SAVE"},
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        return context.mode == "EDIT_MESH" and context.active_object is not None

    def invoke(self, context: bpy.types.Context, event: bpy.types.Event):
        self.extend = bool(event.shift)
        bmeshes, islands, _ = _collect_uv_islands(context)

        if not islands:
            self.report({"WARNING"}, "No UV islands visible in the UV Editor.")
            return {"CANCELLED"}

        hovered_island = _find_island_at_cursor(context, event, bmeshes, islands)
        if hovered_island is None:
            self.report({"WARNING"}, "No UV island found under the cursor.")
            return {"CANCELLED"}

        return self._select_group(context, bmeshes, islands, [hovered_island])

    def execute(self, context: bpy.types.Context):
        # Fallback when triggered from a menu rather than cursor hover
        bmeshes, islands, selected_ids = _collect_uv_islands(context)
        seed_islands = [isl for isl in islands if id(isl) in selected_ids]

        if not seed_islands:
            self.report({"WARNING"}, "Hover over or select a UV island first.")
            return {"CANCELLED"}

        return self._select_group(context, bmeshes, islands, seed_islands)

    def _select_group(
        self,
        context: bpy.types.Context,
        bmeshes: dict[bpy.types.Object, bmesh.types.BMesh],
        islands: list[UVIsland],
        seed_islands: list[UVIsland],
    ):
        matched_islands: list[UVIsland] = []
        matched_ids: set[int] = set()

        # Also recognize any off-grid cluster that already has 2+ islands stacked together
        cluster_counts: dict[tuple[tuple[tuple[int, int], ...], int, int], int] = {}
        for isl in islands:
            key = (
                isl.signature,
                round(isl.min_u / UV_EPS),
                round(isl.min_v / UV_EPS),
            )
            cluster_counts[key] = cluster_counts.get(key, 0) + 1

        for seed in seed_islands:
            seed_cluster_key = (
                seed.signature,
                round(seed.min_u / UV_EPS),
                round(seed.min_v / UV_EPS),
            )
            seed_is_multi_stacked = cluster_counts.get(seed_cluster_key, 0) >= 2

            for candidate in islands:
                if id(candidate) in matched_ids:
                    continue
                cand_cluster_key = (
                    candidate.signature,
                    round(candidate.min_u / UV_EPS),
                    round(candidate.min_v / UV_EPS),
                )
                same_offgrid_stack = (
                    seed.signature == candidate.signature
                    and len(seed.faces) == len(candidate.faces)
                    and (
                        seed_is_multi_stacked
                        or cluster_counts.get(cand_cluster_key, 0) >= 2
                    )
                )
                if _islands_are_stacked_pair(seed, candidate) or same_offgrid_stack:
                    matched_islands.append(candidate)
                    matched_ids.add(id(candidate))

        use_sync = context.scene.tool_settings.use_uv_select_sync

        if use_sync:
            if not self.extend:
                _deselect_all_uvs(bmeshes)
                for bm in bmeshes.values():
                    for v in bm.verts:
                        v.select = False
                    for e in bm.edges:
                        e.select = False
                    for f in bm.faces:
                        f.select = False

            for isl in matched_islands:
                bm = bmeshes[isl.obj]
                uv_layer = bm.loops.layers.uv.active
                for f in isl.faces:
                    f.select = True
                    for e in f.edges:
                        e.select = True
                    for v in f.verts:
                        v.select = True
                    if uv_layer:
                        _set_face_uv_selected(f, uv_layer, True)

            for bm in bmeshes.values():
                bm.select_flush(True)
                if hasattr(bm, "uv_select_sync_from_mesh"):
                    bm.uv_select_sync_from_mesh()
        else:
            if not self.extend:
                _deselect_all_uvs(bmeshes)

            for isl in matched_islands:
                bm = bmeshes[isl.obj]
                uv_layer = bm.loops.layers.uv.active
                for face in isl.faces:
                    _set_face_uv_selected(face, uv_layer, True)

            for bm in bmeshes.values():
                if hasattr(bm, "uv_select_flush_shared"):
                    bm.uv_select_flush_shared()
                if hasattr(bm, "uv_select_flush"):
                    bm.uv_select_flush()

        _flush_all_edit_meshes(bmeshes)

        if context.window and context.window.screen:
            for area in context.window.screen.areas:
                if area.type in {"IMAGE_EDITOR", "VIEW_3D"}:
                    area.tag_redraw()

        self.report({"INFO"}, f"Selected {len(matched_islands)} stacked UV island(s).")
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# UV Editor Right-Click Menu Integration & Registration
# ---------------------------------------------------------------------------

def _draw_uv_context_menu(self, context):
    layout = self.layout
    layout.separator()
    layout.operator(DAE_OT_UVStackAndOffset.bl_idname, icon="UV_SYNC_SELECT")
    layout.operator(DAE_OT_SelectUVStackGroup.bl_idname, icon="SELECT_EXTEND")


classes = (
    DAE_OT_UVStackAndOffset,
    DAE_OT_SelectUVStackGroup,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    if hasattr(bpy.types, "IMAGE_MT_uvs_context_menu"):
        bpy.types.IMAGE_MT_uvs_context_menu.append(_draw_uv_context_menu)


def unregister():
    if hasattr(bpy.types, "IMAGE_MT_uvs_context_menu"):
        bpy.types.IMAGE_MT_uvs_context_menu.remove(_draw_uv_context_menu)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
