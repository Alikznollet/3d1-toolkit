import bpy
import bmesh
from mathutils import Vector


def get_uv_islands(bm, uv_layer, sync_selection, only_selected=True):
    """Groups faces into UV islands based on shared UV coordinates."""
    candidate_faces = []
    for f in bm.faces:
        if not only_selected:
            candidate_faces.append(f)
        elif sync_selection:
            if f.select:
                candidate_faces.append(f)
        else:
            if f.select and any(l[uv_layer].select for l in f.loops):
                candidate_faces.append(f)

    visited = set()
    islands = []
    uv_to_faces = {}

    for f in candidate_faces:
        for loop in f.loops:
            if only_selected and not sync_selection and not loop[uv_layer].select:
                continue
            uv = loop[uv_layer].uv
            key = (loop.vert.index, round(uv.x, 5), round(uv.y, 5))
            uv_to_faces.setdefault(key, []).append(f)

    for f in candidate_faces:
        if f in visited:
            continue
        island = []
        stack = [f]
        visited.add(f)
        while stack:
            curr = stack.pop()
            island.append(curr)
            for loop in curr.loops:
                uv = loop[uv_layer].uv
                key = (loop.vert.index, round(uv.x, 5), round(uv.y, 5))
                for neighbor in uv_to_faces.get(key, []):
                    if neighbor not in visited:
                        visited.add(neighbor)
                        stack.append(neighbor)
        islands.append(island)

    return islands


def get_island_bounds(island, uv_layer):
    """Returns (min_v, max_v, center, size) for a UV island."""
    xs = [l[uv_layer].uv.x for f in island for l in f.loops]
    ys = [l[uv_layer].uv.y for f in island for l in f.loops]
    min_v = Vector((min(xs), min(ys)))
    max_v = Vector((max(xs), max(ys)))
    return min_v, max_v, (min_v + max_v) * 0.5, max_v - min_v


def try_exact_topology_copy(master_island, m_uv_layer, target_island, t_uv_layer, offset):
    """Copies exact per-loop UVs if both islands share identical face/loop structure."""
    if len(master_island) != len(target_island):
        return False

    m_faces = sorted(master_island, key=lambda f: f.index)
    t_faces = sorted(target_island, key=lambda f: f.index)

    for mf, tf in zip(m_faces, t_faces):
        if len(mf.loops) != len(tf.loops):
            return False

    for mf, tf in zip(m_faces, t_faces):
        for ml, tl in zip(mf.loops, tf.loops):
            tl[t_uv_layer].uv = ml[m_uv_layer].uv + offset

    return True


def select_island(island, uv_layer, sync_selection):
    """Selects all faces/loops of a UV island."""
    for f in island:
        if sync_selection:
            f.select = True
        else:
            f.select = True
            for loop in f.loops:
                loop[uv_layer].select = True


class DAE_OT_UVStackAndOffset(bpy.types.Operator):
    bl_idname: str = "dae.uv_stack_and_offset"
    bl_label: str = "Stack & Offset UVs (+1 X)"
    bl_description: str = "Match selected UV islands to the placed island in 0-1 space and shift duplicates by +1 on X"
    bl_options: set[str] = {'REGISTER', 'UNDO'}

    offset_x: bpy.props.FloatProperty(name="X Offset", default=1.0)
    exact_copy: bpy.props.BoolProperty(name="Exact Loop Copy", default=True)
    match_scale: bpy.props.BoolProperty(name="Match Scale", default=True)

    @classmethod
    def poll(cls, context):
        return (
            context.active_object is not None
            and context.active_object.mode == 'EDIT'
            and context.area is not None
            and context.area.type == 'IMAGE_EDITOR'
        )

    def execute(self, context):
        sync_selection = context.scene.tool_settings.use_uv_select_sync
        edit_objects = [
            obj for obj in context.objects_in_mode_unique_data
            if obj.type == 'MESH'
        ]

        if not edit_objects:
            self.report({'WARNING'}, "No mesh objects in Edit Mode.")
            return {'CANCELLED'}

        all_entries = []
        for obj in edit_objects:
            bm = bmesh.from_edit_mesh(obj.data)
            uv_layer = bm.loops.layers.uv.verify()
            for isl in get_uv_islands(bm, uv_layer, sync_selection, only_selected=True):
                all_entries.append((obj, bm, uv_layer, isl))

        if len(all_entries) < 2:
            self.report({'WARNING'}, "Select your placed master island plus at least one duplicate island.")
            return {'CANCELLED'}

        cursor = context.space_data.cursor_location.copy()
        master_entry = None
        for entry in all_entries:
            _, _, uv_layer, isl = entry
            min_v, max_v, _, _ = get_island_bounds(isl, uv_layer)
            if min_v.x <= cursor.x <= max_v.x and min_v.y <= cursor.y <= max_v.y:
                master_entry = entry
                break

        if master_entry is None:
            in_bounds = []
            for entry in all_entries:
                _, _, uv_layer, isl = entry
                _, _, center, _ = get_island_bounds(isl, uv_layer)
                if 0.0 <= center.x <= 1.0 and 0.0 <= center.y <= 1.0:
                    dist = (center - Vector((0.5, 0.5))).length
                    in_bounds.append((dist, entry))
            if in_bounds:
                in_bounds.sort(key=lambda item: item[0])
                master_entry = in_bounds[0][1]

        if master_entry is None:
            master_entry = min(
                all_entries,
                key=lambda e: (get_island_bounds(e[3], e[2])[2] - Vector((0.5, 0.5))).length
            )

        _, _, m_uv_layer, master_island = master_entry
        _, _, m_center, m_size = get_island_bounds(master_island, m_uv_layer)
        offset = Vector((self.offset_x, 0.0))

        updated_meshes = set()
        stacked_count = 0

        for obj, bm, uv_layer, isl in all_entries:
            if isl is master_island:
                continue

            if self.exact_copy and try_exact_topology_copy(master_island, m_uv_layer, isl, uv_layer, offset):
                updated_meshes.add(obj.data)
                stacked_count += 1
                continue

            _, _, i_center, i_size = get_island_bounds(isl, uv_layer)
            if self.match_scale and i_size.x > 1e-6 and i_size.y > 1e-6:
                scale = ((m_size.x / i_size.x) + (m_size.y / i_size.y)) * 0.5
            else:
                scale = 1.0

            for f in isl:
                for loop in f.loops:
                    uv = loop[uv_layer].uv
                    loop[uv_layer].uv = m_center + (uv - i_center) * scale + offset

            updated_meshes.add(obj.data)
            stacked_count += 1

        for mesh_data in updated_meshes:
            bmesh.update_edit_mesh(mesh_data)

        self.report({'INFO'}, f"Stacked and shifted {stacked_count} island(s) by X+{self.offset_x}")
        return {'FINISHED'}


class DAE_OT_SelectUVStackGroup(bpy.types.Operator):
    bl_idname: str = "dae.select_uv_stack_group"
    bl_label: str = "Select Master & Stacked UVs"
    bl_description: str = "Select the master UV island and all matching integer-offset stacked duplicates"
    bl_options: set[str] = {'REGISTER', 'UNDO'}

    tolerance: bpy.props.FloatProperty(name="Tolerance", default=0.001, min=0.00001, max=0.1)

    @classmethod
    def poll(cls, context):
        return (
            context.active_object is not None
            and context.active_object.mode == 'EDIT'
            and context.area is not None
            and context.area.type == 'IMAGE_EDITOR'
        )

    def execute(self, context):
        sync_selection = context.scene.tool_settings.use_uv_select_sync
        edit_objects = [
            obj for obj in context.objects_in_mode_unique_data
            if obj.type == 'MESH'
        ]

        if not edit_objects:
            self.report({'WARNING'}, "No mesh objects in Edit Mode.")
            return {'CANCELLED'}

        selected_signatures = []
        all_mesh_islands = []

        for obj in edit_objects:
            bm = bmesh.from_edit_mesh(obj.data)
            uv_layer = bm.loops.layers.uv.verify()

            sel_islands = get_uv_islands(bm, uv_layer, sync_selection, only_selected=True)
            for isl in sel_islands:
                _, _, center, size = get_island_bounds(isl, uv_layer)
                # Normalize X modulo 1.0 so master (0..1) and offset copies (1..2, 2..3) share a signature
                norm_center = Vector((center.x % 1.0, center.y))
                selected_signatures.append((norm_center, size, len(isl)))

            for isl in get_uv_islands(bm, uv_layer, sync_selection, only_selected=False):
                all_mesh_islands.append((obj, bm, uv_layer, isl))

        if not selected_signatures:
            self.report({'WARNING'}, "Select at least one island in a stack first.")
            return {'CANCELLED'}

        updated_meshes = set()
        matched_count = 0

        for obj, bm, uv_layer, isl in all_mesh_islands:
            _, _, center, size = get_island_bounds(isl, uv_layer)
            norm_center = Vector((center.x % 1.0, center.y))
            face_count = len(isl)

            for sig_center, sig_size, sig_faces in selected_signatures:
                if face_count != sig_faces:
                    continue
                # Handle wrap-around near 0.0 / 1.0 boundary cleanly
                dx = abs(norm_center.x - sig_center.x)
                dx = min(dx, 1.0 - dx)
                dy = abs(norm_center.y - sig_center.y)
                if (
                    dx <= self.tolerance
                    and dy <= self.tolerance
                    and abs(size.x - sig_size.x) <= self.tolerance
                    and abs(size.y - sig_size.y) <= self.tolerance
                ):
                    select_island(isl, uv_layer, sync_selection)
                    updated_meshes.add(obj.data)
                    matched_count += 1
                    break

        for mesh_data in updated_meshes:
            bmesh.update_edit_mesh(mesh_data)

        self.report({'INFO'}, f"Selected {matched_count} stacked island(s).")
        return {'FINISHED'}


class DAE_PT_UVStackPanel(bpy.types.Panel):
    bl_label = "UV Stack"
    bl_idname = "DAE_PT_UVStackPanel"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_category = 'DAE Toolkit'

    def draw(self, context):
        layout = self.layout
        col = layout.column(align=True)
        col.operator(DAE_OT_UVStackAndOffset.bl_idname, icon='UV_SYNC_SELECT')
        col.operator(DAE_OT_SelectUVStackGroup.bl_idname, icon='RESTRICT_SELECT_OFF')


def menu_func(self, context):
    self.layout.separator()
    self.layout.operator(DAE_OT_UVStackAndOffset.bl_idname, icon='UV_SYNC_SELECT')
    self.layout.operator(DAE_OT_SelectUVStackGroup.bl_idname, icon='RESTRICT_SELECT_OFF')


classes = (
    DAE_OT_UVStackAndOffset,
    DAE_OT_SelectUVStackGroup,
    DAE_PT_UVStackPanel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.IMAGE_MT_uvs_context_menu.append(menu_func)


def unregister():
    bpy.types.IMAGE_MT_uvs_context_menu.remove(menu_func)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
