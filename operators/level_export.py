import datetime
import json
import math
import os

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty
from bpy_extras.io_utils import ExportHelper


class LEVELDESIGN_OT_export_level(bpy.types.Operator, ExportHelper):
    """Export level scene (meshes + lights) to FBX or GLTF with a sidecar JSON file containing entity, light, and mesh metadata"""

    bl_idname = "leveldesign.export_level"
    bl_label = "Export Level"
    bl_options = {'PRESET'}

    filename_ext = '.glb'

    filter_glob: StringProperty(
        default="*.fbx;*.glb;*.gltf",
        options={'HIDDEN'},
    )

    _FORMAT_EXTENSIONS = {
        'FBX': '.fbx',
        'GLB': '.glb',
        'GLTF_SEPARATE': '.gltf',
    }

    # Formats that embed textures - default export_textures to False
    # since the Godot importer resolves them from textures_dir instead.
    _FORMATS_EMBED_TEXTURES = {'FBX', 'GLB'}

    def _on_format_changed(self, _context):
        """Called when the user changes the format dropdown.

        Updates the file extension in the dialog and syncs the
        export_textures default (off for GLB/FBX, on for GLTF Separate).
        """
        new_ext = self._FORMAT_EXTENSIONS.get(self.export_format, '.glb')

        if self.filepath:
            base = os.path.splitext(self.filepath)[0]
            self.filepath = base + new_ext

        self.__class__.filename_ext = new_ext

        self.export_textures = self.export_format not in self._FORMATS_EMBED_TEXTURES

    export_format: EnumProperty(
        name="Format",
        items=[
            ('FBX', "FBX (.fbx)", "Export as FBX file - textures can be embedded"),
            (
                'GLB',
                "GLB (.glb)",
                "Export as single binary glTF file - textures embedded",
            ),
            (
                'GLTF_SEPARATE',
                "GLTF + Bin + Textures",
                "Export as separate glTF, .bin, and texture files",
            ),
        ],
        default='GLB',
        update=_on_format_changed,
    )

    export_scale: FloatProperty(
        name="Scale",
        description="Scale factor to apply to exported geometry",
        default=1.0,
        min=0.001,
        max=1000.0,
        soft_min=0.01,
        soft_max=100.0,
    )

    export_textures: BoolProperty(
        name="Export Textures",
        description="Include textures in the exported file. When disabled, "
        "the scene file will be much smaller - the Godot importer "
        "resolves albedo and normal textures from your project's "
        "textures directory using the sidecar material mappings instead",
        default=False,
    )

    export_normals: BoolProperty(
        name="Export Normals",
        description="Include vertex normals in the export",
        default=True,
    )

    export_lights: BoolProperty(
        name="Export Lights",
        description="Include light objects in the exported scene file. "
        "When disabled, lights are omitted from the GLB/FBX - the Godot "
        "importer constructs them from sidecar data instead (more reliable)",
        default=False,
    )

    export_apply_modifiers: BoolProperty(
        name="Apply Modifiers",
        description="Apply modifiers before exporting",
        default=True,
    )

    light_range_factor: FloatProperty(
        name="Light Range Factor",
        description="Multiplier for light range values in the sidecar",
        default=1.0,
        min=0.001,
        max=1000.0,
        soft_min=0.01,
        soft_max=100.0,
    )

    light_energy_factor: FloatProperty(
        name="Light Energy Factor",
        description="Multiplier for light energy values in the sidecar",
        default=1.0,
        min=0.001,
        max=1000.0,
        soft_min=0.01,
        soft_max=100.0,
    )

    def execute(self, context):
        if self.export_format == 'FBX':
            if not self.filepath.lower().endswith('.fbx'):
                self.filepath = os.path.splitext(self.filepath)[0] + '.fbx'
        elif self.export_format == 'GLB':
            if not self.filepath.lower().endswith('.glb'):
                self.filepath = os.path.splitext(self.filepath)[0] + '.glb'
        elif self.export_format == 'GLTF_SEPARATE':
            if not self.filepath.lower().endswith('.gltf'):
                self.filepath = os.path.splitext(self.filepath)[0] + '.gltf'

        # Derive sidecar path: my_level.glb -> my_level_entities.json
        base_path = os.path.splitext(self.filepath)[0]
        sidecar_path = base_path + '_entities.json'

        meshes_data = self._collect_meshes(context)
        lights_data = self._collect_lights(context)
        entities_data = self._collect_entities(context)
        materials_data = self._collect_materials(context)

        sidecar = {
            'anvil_version': '1.3.3',
            'blender_version': '.'.join(str(v) for v in bpy.app.version),
            'export_timestamp': datetime.datetime.now().isoformat(),
            'export_format': self.export_format,
            'export_textures': self.export_textures,
            'export_lights': self.export_lights,
            'coordinate_system': 'z_up_right_handed',
            'export_scale': self.export_scale,
            'meshes': meshes_data,
            'lights': lights_data,
            'entities': entities_data,
            'materials': materials_data,
        }

        with open(sidecar_path, 'w', encoding='utf-8') as f:
            json.dump(sidecar, f, indent=2)

        # Temporarily hide proxy children so they are excluded from the
        # scene file export (they are purely visual Blender proxies).
        hidden_proxies = []
        for obj in context.scene.objects:
            if obj.get("anvil_is_proxy_child"):
                obj.hide_set(True)
                hidden_proxies.append(obj)

        try:
            if self.export_format == 'FBX':
                bpy.ops.export_scene.fbx(
                    filepath=self.filepath,
                    use_selection=False,
                    use_visible=True,
                    global_scale=self.export_scale,
                    apply_scale_options='FBX_SCALE_ALL',
                    use_mesh_modifiers=self.export_apply_modifiers,
                    # Always keep path_mode='COPY' so material slots are
                    # preserved.  When textures are disabled we just skip
                    # embedding them - materials (names, colors) still export.
                    path_mode='COPY' if self.export_textures else 'AUTO',
                    embed_textures=self.export_textures,
                    bake_anim=False,
                )
            elif self.export_format in ('GLB', 'GLTF_SEPARATE'):
                fmt = 'GLB' if self.export_format == 'GLB' else 'GLTF_SEPARATE'
                gltf_kwargs = {
                    'filepath': self.filepath,
                    'export_format': fmt,
                    'export_texcoords': True,
                    'export_normals': self.export_normals,
                    'export_lights': self.export_lights,
                    'export_materials': 'EXPORT',
                    'export_apply': self.export_apply_modifiers,
                    'use_selection': False,
                    'use_visible': True,
                }
                if not self.export_textures:
                    op_props = bpy.ops.export_scene.gltf.get_rna_type()
                    if op_props and 'export_image_format' in op_props.properties:
                        gltf_kwargs['export_image_format'] = 'NONE'
                bpy.ops.export_scene.gltf(**gltf_kwargs)
        finally:
            for obj in hidden_proxies:
                obj.hide_set(False)

        props = context.scene.level_design_props
        props.last_level_export_filepath = self.filepath
        props.last_level_export_format = self.export_format
        props.last_level_export_scale = self.export_scale
        props.last_level_export_textures = self.export_textures
        props.last_level_export_normals = self.export_normals
        props.last_level_export_lights = self.export_lights
        props.last_level_export_apply_modifiers = self.export_apply_modifiers
        props.last_level_export_light_range_factor = self.light_range_factor
        props.last_level_export_light_energy_factor = self.light_energy_factor

        self.report(
            {'INFO'}, f"Level exported to {self.filepath} with sidecar {sidecar_path}"
        )
        return {'FINISHED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        layout.prop(self, 'export_format')
        layout.separator()

        layout.prop(self, 'export_scale')
        layout.prop(self, 'export_textures')
        layout.prop(self, 'export_normals')
        layout.prop(self, 'export_lights')
        layout.prop(self, 'export_apply_modifiers')

        layout.separator()
        header = layout.box()
        header.label(text="Sidecar Light Settings", icon='LIGHT')
        header.prop(self, 'light_range_factor')
        header.prop(self, 'light_energy_factor')

    def _collect_meshes(self, context):
        """Collect metadata for all visible mesh objects in the scene.

        Skips objects whose name ends with '-col' (collision-only meshes).
        Auto-detects collision type by naming convention:
        - If an object has children whose name ends with '-col', its
          collision_type is "convex" and the child names are listed in
          "collision_meshes".  Hidden '-col' children are included too.
        - Otherwise the collision_type falls back to "trimesh".
        """
        meshes = {}

        for obj in context.scene.objects:
            if obj.type != 'MESH':
                continue
            if not obj.visible_get():
                continue
            if obj.name.endswith('-col'):
                continue
            if obj.get("anvil_is_proxy_child"):
                continue

            col_children = [
                child.name for child in obj.children if child.name.endswith('-col')
            ]

            if col_children:
                meshes[obj.name] = {
                    'collision_type': 'convex',
                    'collision_meshes': col_children,
                }
            else:
                meshes[obj.name] = {
                    'collision_type': 'trimesh',
                }

        return meshes

    def _collect_lights(self, context):
        """Collect metadata for all visible light objects in the scene.

        Gathers color, energy, type, range, falloff, position, and rotation
        for each light, applying the configured energy and range factors.
        """
        light_type_map = {
            'POINT': 'omni',
            'SPOT': 'spot',
            'SUN': 'directional',
            'AREA': 'area',
        }

        lights = {}

        for obj in context.scene.objects:
            if obj.type != 'LIGHT':
                continue
            if not obj.visible_get():
                continue

            light = obj.data

            color = [light.color.r, light.color.g, light.color.b]
            multiplier = light.energy * self.light_energy_factor
            type_str = light_type_map.get(light.type, 'unknown')

            range_val = 0.0
            if light.type in ('POINT', 'SPOT'):
                custom_range = getattr(obj, 'anvil_light_range', 0.0)
                if custom_range > 0.0:
                    range_val = custom_range * self.light_range_factor
                elif light.use_custom_distance:
                    range_val = light.cutoff_distance * self.light_range_factor
                else:
                    range_val = light.shadow_soft_size * self.light_range_factor

            falloff = 0.0
            if light.type == 'SPOT':
                falloff = math.degrees(light.spot_size)

            position = [obj.location.x, obj.location.y, obj.location.z]
            rotation = [
                math.degrees(obj.rotation_euler.x),
                math.degrees(obj.rotation_euler.y),
                math.degrees(obj.rotation_euler.z),
            ]

            light_entry = {
                'type': type_str,
                'color': color,
                'energy': multiplier,
                'range': range_val,
                'position': position,
                'rotation': rotation,
            }

            if light.type == 'SPOT':
                light_entry['falloff'] = falloff

            lights[obj.name] = light_entry

        return lights

    def _collect_entities(self, context):
        """Collect entity/prefab instance data from the scene.

        Iterates all objects with ``anvil_prefab_type`` set and builds a
        dict of entity entries keyed by object name.  Each entry contains
        the prefab type, transform, metadata key/value pairs, and
        reference-resolution helpers (prefab_refs, prefab_ref_keys,
        trigger_id_keys, proxy_mesh).

        Returns:
            Dict mapping object name → entity data dict.
        """
        entities = {}
        scale = self.export_scale

        for obj in context.scene.objects:
            ptype = getattr(obj, "anvil_prefab_type", "")
            if not ptype:
                continue

            # --- Transform (Z-up, right-handed) -----------------------
            loc = obj.matrix_world.translation
            rot = obj.matrix_world.to_euler()
            position = [loc.x * scale, loc.z * scale, -loc.y * scale]
            rotation = [math.degrees(rot.x), math.degrees(rot.z), -math.degrees(rot.y)]

            # --- Metadata ---------------------------------------------
            metadata = {}
            prefab_refs = []
            prefab_ref_keys = []

            for entry in obj.anvil_prefab_metadata:
                fname = entry.field_name
                ftype = entry.field_type

                if ftype == "STRING":
                    metadata[fname] = entry.value_string
                elif ftype == "FLOAT":
                    metadata[fname] = entry.value_float
                elif ftype == "INT":
                    metadata[fname] = entry.value_int
                elif ftype == "BOOL":
                    metadata[fname] = entry.value_bool
                elif ftype == "PREFAB_REF":
                    # Resolve ref_object pointer to the target's name
                    ref_name = ""
                    if entry.ref_object is not None:
                        ref_name = entry.ref_object.name
                        prefab_refs.append(ref_name)
                    metadata[fname] = ref_name
                    prefab_ref_keys.append(fname)
                elif ftype == 'PREFAB_REFS_ARRAY':
                    ref_list = []
                    for ref_entry in entry.ref_objects:
                        if ref_entry.ref_object is not None:
                            prefab_refs.append(ref_entry.ref_object.name)
                            ref_list.append(ref_entry.ref_object.name)
                    metadata[fname] = ref_list
                    prefab_ref_keys.append(fname)

            # --- Proxy mesh -------------------------------------------
            proxy_mesh_name = None
            # Look up template to find proxy_mesh reference
            for tmpl in context.scene.anvil_prefab_templates:
                if tmpl.template_name == ptype:
                    if tmpl.proxy_mesh:
                        if tmpl.proxy_mesh.data:
                            proxy_mesh_name = tmpl.proxy_mesh.data.name
                        else:
                            proxy_mesh_name = tmpl.proxy_mesh.name
                    break

            entity_entry = {
                "type": ptype,
                "position": position,
                "rotation": rotation,
                "metadata": metadata,
            }

            if prefab_refs:
                entity_entry["prefab_refs"] = prefab_refs
            if prefab_ref_keys:
                entity_entry["prefab_ref_keys"] = prefab_ref_keys

            if proxy_mesh_name:
                entity_entry["proxy_mesh"] = proxy_mesh_name

            entities[obj.name] = entity_entry

        return entities

    def _collect_materials(self, context):
        """Collect material-to-texture mappings for the sidecar.

        Maps each material name to its original albedo texture filename,
        so the engine importer can find the correct textures by name
        instead of relying on the GLTF/FBX exporter's renamed copies.
        """
        materials = {}
        seen = set()

        for obj in context.scene.objects:
            if obj.type != 'MESH':
                continue
            if not obj.visible_get():
                continue

            for slot in obj.material_slots:
                mat = slot.material
                if not mat or mat.name in seen:
                    continue
                seen.add(mat.name)

                mat_entry = {'name': mat.name}

                if mat.use_nodes and mat.node_tree:
                    for node in mat.node_tree.nodes:
                        if node.type == 'TEX_IMAGE' and node.image:
                            img = node.image
                            is_normal = False
                            is_albedo = False
                            for output in node.outputs:
                                for link in output.links:
                                    to_node = link.to_node
                                    to_socket = link.to_socket
                                    if to_node.type == 'BSDF_PRINCIPLED':
                                        if to_socket.name == 'Base Color':
                                            is_albedo = True
                                        elif to_socket.name == 'Normal':
                                            is_normal = True
                                    elif to_node.type == 'NORMAL_MAP':
                                        is_normal = True

                            if img.filepath:
                                original_filename = os.path.basename(
                                    bpy.path.abspath(img.filepath)
                                )
                            else:
                                original_filename = img.name

                            base_name = os.path.splitext(original_filename)[0]

                            if is_albedo:
                                mat_entry['albedo_texture'] = original_filename
                                mat_entry['albedo_base_name'] = base_name
                            elif is_normal:
                                mat_entry['normal_texture'] = original_filename
                                mat_entry['normal_base_name'] = base_name

                clean_name = mat.name
                if clean_name.startswith('IMG_'):
                    clean_name = clean_name[4:]
                name_base, name_ext = os.path.splitext(clean_name)
                if name_ext.lower() in (
                    '.png',
                    '.jpg',
                    '.jpeg',
                    '.tga',
                    '.bmp',
                    '.webp',
                    '.tif',
                    '.tiff',
                    '.exr',
                    '.hdr',
                ):
                    clean_name = name_base
                mat_entry['clean_name'] = clean_name

                materials[mat.name] = mat_entry

        return materials


class LEVELDESIGN_OT_export_level_quick(bpy.types.Operator):
    """Quick export level using last export settings (no dialog)"""

    bl_idname = "leveldesign.export_level_quick"
    bl_label = "Quick Export Level"

    @classmethod
    def poll(cls, context):
        props = context.scene.level_design_props
        return props.last_level_export_filepath != ''

    def execute(self, context):
        props = context.scene.level_design_props

        if not props.last_level_export_filepath:
            self.report(
                {'ERROR'},
                "No previous level export path. Use File > Export > Level Export first.",
            )
            return {'CANCELLED'}

        return bpy.ops.leveldesign.export_level(
            filepath=props.last_level_export_filepath,
            export_format=props.last_level_export_format,
            export_scale=props.last_level_export_scale,
            export_textures=props.last_level_export_textures,
            export_normals=props.last_level_export_normals,
            export_lights=props.last_level_export_lights,
            export_apply_modifiers=props.last_level_export_apply_modifiers,
            light_range_factor=props.last_level_export_light_range_factor,
            light_energy_factor=props.last_level_export_light_energy_factor,
        )


def menu_func_export(self, context):
    self.layout.operator(
        LEVELDESIGN_OT_export_level.bl_idname,
        text="Level Export (.fbx/.gltf + sidecar)",
    )


def register():
    bpy.utils.register_class(LEVELDESIGN_OT_export_level)
    bpy.utils.register_class(LEVELDESIGN_OT_export_level_quick)
    bpy.types.TOPBAR_MT_file_export.append(menu_func_export)


def unregister():
    bpy.types.TOPBAR_MT_file_export.remove(menu_func_export)
    bpy.utils.unregister_class(LEVELDESIGN_OT_export_level_quick)
    bpy.utils.unregister_class(LEVELDESIGN_OT_export_level)
