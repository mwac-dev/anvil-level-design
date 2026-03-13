## Godot import tool for Anvil Level Design (Blender) exports.
##
## Reads a sidecar JSON and processes the companion scene file
## (FBX, GLB, or GLTF):
##   - Adds collision bodies (trimesh or convex per mesh)
##   - Spawns entity nodes (triggers, kill volumes, doors, etc.)
##   - Resolves trigger references into live node connections
##   - Applies metadata to entity nodes and mapped scenes
##   - Verifies/fixes normal map assignment on materials
##
## Supported scene formats:
##   - FBX (.fbx) - imported by Godot's FBX importer
##   - GLB (.glb) - binary glTF, imported natively by Godot 4.x
##   - GLTF (.gltf) - separate glTF + .bin + textures, imported natively
##   All three are auto-imported by Godot into internal scene resources.
##   You can point scene_path at the original file (.fbx/.glb/.gltf)
##   or at the generated .tscn/.scn - both work.
##
## Usage (tool script on a Node3D):
##   1. Copy this file into your Godot project (e.g. scripts/level_importer.gd)
##   2. Import your scene into Godot normally (drag into FileSystem or copy to project)
##   3. Create a Node3D in your scene, attach this script
##   4. In the Inspector, set scene_path to the imported scene file
##      and sidecar_path to the companion _entities.json
##   5. Toggle "import_now" in the Inspector to run the import
##
## Usage (from code):
##   var root = LevelImporter.build_level(
##       "res://levels/my_level.glb",
##       "res://levels/my_level_entities.json"
##   )
##   add_child(root)
##
## Coordinate conversion:
##   Blender is Z-up (X=right, Y=forward, Z=up).
##   The FBX/GLTF exporters convert mesh coordinates to Y-up automatically.
##   Entity transforms in the JSON are still in Blender's Z-up space,
##   so this script converts them: Godot(x,y,z) = Blender(x, z, -y).
##
## Persistent materials:
##   On first import, each material is saved as a .tres file in a
##   materials directory (auto-derived from scene_path, or set explicitly).
##   On reimport, saved versions are loaded instead - so your edits
##   (custom shaders, tweaked normal maps, etc.) survive.
##
## Prefab references:
##   Entities can reference each other via two mechanisms exported in
##   the sidecar JSON:
##     1. prefab_refs: array of entity names (set via the panel picker
##        in Blender - e.g. a door stores ["lever_01"])
##     2. prefab_ref_keys: metadata field names whose values are entity
##        names (PREFAB_REF → single name) or arrays of entity names
##        (PREFAB_REFS_ARRAY → ["Lever", "Lever.001"]).
##   Both are resolved after all entities are created (two-pass).
##   Each resolved reference is stored as:
##     - NodePath via set() to populate @export vars on mapped scenes
##     - Metadata entries (anvil_metadata, linked_triggers) for runtime

@tool
class_name LevelImporter
extends Node3D

## Conversion factor: Blender light range (scene units) → Godot omni_range/spot_range.
const LIGHT_RANGE_FACTOR := 0.80

## Conversion factor: Blender light multiplier → Godot light_energy.
const LIGHT_ENERGY_FACTOR := 0.004

## Blender light colors may appear over-saturated in Godot's PBR pipeline.
## Scale HSV saturation by this factor on import.
const LIGHT_SATURATION_FACTOR := 0.4

## Imported scene file (.tscn, .fbx, .glb, .gltf - whatever Godot recognises).
@export_file("*.tscn", "*.fbx", "*.glb", "*.gltf") var scene_path: String

## Companion sidecar JSON exported by Anvil Level Design.
@export_file("*.json") var sidecar_path: String

## Directory that contains your textures (for normal-map fallback lookup).
## Leave empty to skip material verification.
@export_dir var textures_dir: String

## Directory to save/load persistent material .tres files.
## Leave empty to auto-derive from scene_path (e.g. my_level_materials/).
@export_dir var materials_dir: String

## Maps entity type names to PackedScene resources.
## Create an AnvilEntityMap resource (.tres), fill in entries, and assign here.
## Entities with a matching scene will be instantiated from it instead of
## receiving a placeholder Node3D.  Leave empty to use default placeholders.
@export var entity_map: AnvilEntityMap

## Toggle ON in the Inspector to run the import.  Resets itself afterwards.
@export var import_now: bool = false:
	set(value):
		if value and Engine.is_editor_hint():
			import_now = false
			_run_import()

# ---------------------------------------------------------------
#  Public API  (call these from code if you prefer)
# ---------------------------------------------------------------

## One-shot: instantiate the scene, process it, return the root node.
## Caller is responsible for add_child() and setting owner.
static func build_level(
	p_scene_path: String,
	p_sidecar_path: String,
	p_textures_dir: String = "",
	p_materials_dir: String = "",
	p_entity_map: AnvilEntityMap = null,
) -> Node3D:
	var scene: PackedScene = _load_scene(p_scene_path)
	if not scene:
		push_error("LevelImporter: could not load scene '%s'" % p_scene_path)
		return null

	var root: Node3D = scene.instantiate()

	var file := FileAccess.open(p_sidecar_path, FileAccess.READ)
	if not file:
		push_error("LevelImporter: could not open sidecar '%s'" % p_sidecar_path)
		return root

	var data = JSON.parse_string(file.get_as_text())
	file.close()
	if not data is Dictionary:
		push_error("LevelImporter: sidecar is not valid JSON")
		return root

	# Detect source format for any format-specific handling
	var source_format := _detect_format(p_scene_path, data)
	print("LevelImporter: detected source format: %s" % source_format)

	# 1. Collision
	if data.has("meshes"):
		setup_collision(root, data["meshes"])

	# 2. Materials (albedo/texture assignment + normal-map safety net)
	#    Must run BEFORE persistent materials so that textures and normals
	#    are assigned on the scene's original materials (which still carry
	#    their resource_name for sidecar matching). The fully-textured
	#    materials are then saved to .tres in step 3.
	#    When textures were NOT exported with the scene file, the importer
	#    resolves albedo textures from textures_dir using sidecar mappings.
	var sidecar_materials: Dictionary = data.get("materials", {})
	var textures_exported: bool = data.get("export_textures", true)
	if p_textures_dir != "":
		setup_materials(root, p_textures_dir, sidecar_materials, source_format, textures_exported)

	# 3. Persistent materials (save/load .tres overrides)
	#    Runs AFTER texture assignment so first-time .tres files include
	#    the resolved albedo + normal textures. On reimport, existing
	#    .tres files are loaded (preserving user edits) and setup_materials
	#    will skip surfaces that already have textures assigned.
	if p_materials_dir != "":
		setup_persistent_materials(root, p_materials_dir, sidecar_materials)

	# 4. Entities (two-pass: create all, then resolve trigger references)
	if data.has("entities"):
		setup_entities(root, data["entities"], p_entity_map)

	# 5. Lights - construct from sidecar data
	#    Remove any lights that came from the scene file (unreliable),
	#    then build fresh lights from the sidecar.
	var lights_exported: bool = data.get("export_lights", true)
	if data.has("lights"):
		setup_lights(root, data["lights"], lights_exported)

	return root

# ---------------------------------------------------------------
#  Scene loading helpers
# ---------------------------------------------------------------

## Load a scene file, handling differences between FBX, GLB, and GLTF.
##
## Godot 4.x auto-imports .fbx/.glb/.gltf files on first access and
## creates a corresponding .import file. ResourceLoader can load
## the original file path directly - Godot redirects to the imported
## resource internally. We use CACHE_MODE_REPLACE so re-exports
## from Blender are picked up immediately without restarting the editor.
static func _load_scene(p_scene_path: String) -> PackedScene:
	var is_uid := p_scene_path.begins_with("uid://")

	if is_uid:
		var scene = ResourceLoader.load(
			p_scene_path, "", ResourceLoader.CACHE_MODE_REPLACE
		)
		if scene is PackedScene:
			return scene as PackedScene
		push_error(
			"LevelImporter: could not load uid path '%s'. "
			% p_scene_path
			+"Make sure the resource exists and has been imported."
		)
		return null

	var ext := p_scene_path.get_extension().to_lower()

	# For .tscn / .scn files, load directly (these are already Godot scenes)
	# For .fbx / .glb / .gltf, Godot's import system handles them transparently
	if ext in ["tscn", "scn", "fbx", "glb", "gltf"]:
		var scene = ResourceLoader.load(
			p_scene_path, "", ResourceLoader.CACHE_MODE_REPLACE
		)
		if scene is PackedScene:
			return scene as PackedScene
		# If the original file can't be loaded directly (e.g. import not
		# finished yet), try loading the Godot-generated .import redirect.
		# Godot typically creates <filename>.import alongside the source.
		if ext in ["glb", "gltf", "fbx"]:
			push_warning(
				"LevelImporter: '%s' not yet imported by Godot. "
				% p_scene_path
				+"Make sure the file is inside your project's res:// tree "
				+"and Godot has finished importing it."
			)
		return null

	push_error("LevelImporter: unsupported scene file extension '%s'" % ext)
	return null


## Detect the source format from the sidecar metadata and/or file extension.
## Returns one of: "fbx", "glb", "gltf", "tscn", or "unknown".
## Handles uid:// paths gracefully (no extension available - relies on sidecar).
static func _detect_format(p_scene_path: String, sidecar_data: Dictionary) -> String:
	if sidecar_data.has("export_format"):
		var fmt: String = sidecar_data["export_format"]
		match fmt.to_upper():
			"FBX":
				return "fbx"
			"GLB":
				return "glb"
			"GLTF_SEPARATE":
				return "gltf"

	# Fall back to file extension (not available for uid:// paths)
	if not p_scene_path.begins_with("uid://"):
		var ext := p_scene_path.get_extension().to_lower()
		match ext:
			"fbx":
				return "fbx"
			"glb":
				return "glb"
			"gltf":
				return "gltf"
			"tscn", "scn":
				return "tscn"

	return "unknown"

# ---------------------------------------------------------------
#  Collision
# ---------------------------------------------------------------

## Walk the scene tree and add StaticBody3D + collision shapes
## based on the "meshes" section of the sidecar.
##
## Collision type is determined by convention:
##   - If a mesh has -col children listed in "collision_meshes",
##     a convex shape is created from each -col mesh.
##   - Otherwise, a trimesh shape is created from the render mesh.
static func setup_collision(root: Node3D, meshes: Dictionary) -> void:
	for mesh_inst in _find_all_mesh_instances(root):
		var node_name := mesh_inst.name as String

		# Collision-only meshes are used by their parent - skip them here
		if node_name.ends_with("-col"):
			continue

		if not meshes.has(node_name):
			continue

		var info: Dictionary = meshes[node_name]
		var col_type: String = info.get("collision_type", "trimesh")

		match col_type:
			"trimesh":
				_add_trimesh_collision(mesh_inst)
			"convex":
				var col_mesh_names: Array = info.get("collision_meshes", [])
				_add_convex_collision(mesh_inst, root, col_mesh_names)


static func _add_trimesh_collision(mesh_inst: MeshInstance3D) -> void:
	if not mesh_inst.mesh:
		return
	var shape := mesh_inst.mesh.create_trimesh_shape()
	if not shape:
		return
	var body := StaticBody3D.new()
	body.name = &"StaticBody"
	var col := CollisionShape3D.new()
	col.shape = shape
	col.name = &"CollisionShape"
	body.add_child(col)
	mesh_inst.add_child(body)
	body.owner = mesh_inst.owner
	col.owner = mesh_inst.owner


## Add convex collision shapes from dedicated -col child meshes.
## Each -col mesh gets its own ConvexPolygonShape3D inside a shared
## StaticBody3D on the render mesh.  The -col meshes are hidden
## after their shapes are extracted.
##
## If col_mesh_names is empty (shouldn't happen with the new exporter,
## but handled for safety), falls back to generating a convex hull
## from the render mesh itself.
static func _add_convex_collision(
	mesh_inst: MeshInstance3D,
	root: Node3D,
	col_mesh_names: Array,
) -> void:
	var body := StaticBody3D.new()
	body.name = &"StaticBody"
	var shape_count := 0

	if col_mesh_names.size() > 0:
		for col_name in col_mesh_names:
			var found := _find_node_by_name(root, col_name as String)
			if not found is MeshInstance3D:
				push_warning("LevelImporter: collision mesh '%s' not found for '%s'" % [col_name, mesh_inst.name])
				continue
			var col_node := found as MeshInstance3D
			if not col_node.mesh:
				continue

			var shape := col_node.mesh.create_convex_shape()
			if not shape:
				continue

			var col := CollisionShape3D.new()
			col.shape = shape
			col.name = &"CollisionShape_%d" % shape_count
			body.add_child(col)
			shape_count += 1

			# Hide the collision visual - it exists only for collision
			col_node.visible = false
	else:
		# Fallback: generate convex hull from the render mesh itself
		if not mesh_inst.mesh:
			body.queue_free()
			return
		var shape := mesh_inst.mesh.create_convex_shape()
		if not shape:
			body.queue_free()
			return
		var col := CollisionShape3D.new()
		col.shape = shape
		col.name = &"CollisionShape"
		body.add_child(col)
		shape_count += 1

	if shape_count == 0:
		body.queue_free()
		return

	mesh_inst.add_child(body)
	body.owner = mesh_inst.owner
	for child in body.get_children():
		child.owner = mesh_inst.owner

# ---------------------------------------------------------------
#  Entities
# ---------------------------------------------------------------

## Spawn entity nodes from the "entities" section of the sidecar.
## Uses a two-pass approach:
##   Pass 1 - create all entity nodes, stash metadata, build lookup tables
##   Pass 2 - resolve trigger references into live node connections
static func setup_entities(
	root: Node3D,
	entities: Dictionary,
	p_entity_map: AnvilEntityMap = null,
) -> void:
	var ent_root := Node3D.new()
	ent_root.name = &"Entities"
	root.add_child(ent_root)
	ent_root.owner = root

	# -- Pass 1: create every entity node --
	var node_map: Dictionary = {} # entity_name  -> Node3D

	for entity_name in entities:
		var edata: Dictionary = entities[entity_name]
		var entity_type: String = edata.get("type", "")
		var metadata: Dictionary = edata.get("metadata", {})

		# Check if this entity was already imported via the scene file (as a null/Node3D).
		# Only search outside our Entities subtree to avoid matching nodes
		# inside previously instantiated mapped scenes.
		# FBX/GLB importers sanitize node names (e.g. Blender's "Lever.001"
		# becomes "Lever_001"), so try the sanitized name as a fallback.
		var existing: Node = null
		var search_names: Array[String] = [entity_name]
		var sanitized: String = entity_name.validate_node_name()
		if sanitized != entity_name:
			search_names.append(sanitized)
		for sname in search_names:
			for child in root.get_children():
				if child == ent_root:
					continue
				var found := _find_node_by_name(child, sname)
				if found:
					existing = found
					break
			if existing:
				break
		var scene_xform: Transform3D
		var use_scene_xform := false
		var proxy_children: Array[Node] = []
		if existing and existing != root and existing != ent_root:
			scene_xform = existing.transform
			use_scene_xform = true
			for c in existing.get_children():
				proxy_children.append(c)
			for c in proxy_children:
				existing.remove_child(c)
			existing.get_parent().remove_child(existing)
			existing.queue_free()

		# Create the right node type
		var node: Node3D = _create_entity_node(
			entity_type, entity_name, metadata, p_entity_map
		)

		# Reattach visual proxy children from the scene node - but only for
		# placeholder/built-in entities.  Mapped scenes (.tscn) already
		# contain their own visuals, so proxy meshes would be duplicates.
		var has_scene := (
			p_entity_map != null
			and p_entity_map.has_type(entity_type)
		)
		if has_scene:
			for c in proxy_children:
				c.queue_free()
		else:
			for c in proxy_children:
				node.add_child(c)

		ent_root.add_child(node)

		# Transform
		if use_scene_xform:
			node.transform = scene_xform
		else:
			var pos: Array = edata.get("position", [0, 0, 0])
			var rot: Array = edata.get("rotation", [0, 0, 0])
			node.position = Vector3(pos[0], pos[1], pos[2])
			node.rotation_degrees = Vector3(rot[0], rot[1], rot[2])

		# Stash metadata
		node.set_meta(&"entity_type", entity_type)
		var ref_key_set: Array = edata.get("prefab_ref_keys", [])
		if metadata.size() > 0:
			node.set_meta(&"anvil_metadata", metadata)
			# Push each field via set() - silently populates @export vars
			# on mapped scenes if they match, does nothing otherwise.
			# Skip ref keys they'll be resolved to NodePaths in Pass 2.
			for key in metadata:
				if key in ref_key_set:
					continue
				node.set(key, metadata[key])
		if edata.has("is_trigger"):
			node.set_meta(&"is_trigger", true)

		node.owner = root
		_set_owner_recursive(node, root)

		node_map[entity_name] = node

	# -- Pass 2: resolve prefab references --
	_resolve_prefab_references(entities, node_map)


## Walk every entity and resolve its outgoing trigger references into
## live node connections.
##
## Two reference mechanisms from the sidecar:
##   1. prefab_refs - array of entity *names* (panel picker).
##      e.g. door has prefab_refs: ["lever_01"]
##   2. prefab_ref_keys - metadata field *names* whose values are
##      entity names (PREFAB_REF) or arrays of entity names
##      (PREFAB_REFS_ARRAY), resolved by lookup in node_map.
##
## For every resolved link:
##   - The referencing node gets set_meta("linked_triggers", [...])
##     containing all target nodes.
##   - For prefab_ref_keys, the field is overwritten via set() with the
##     NodePath (or Array[NodePath]) to populate @export vars on mapped
##     scenes.
##   - Each target gets a reverse set_meta("linked_entities", [...])
##     so it knows who points at it.
static func _resolve_prefab_references(
	entities: Dictionary,
	node_map: Dictionary,
) -> void:
	for entity_name in entities:
		var edata: Dictionary = entities[entity_name]
		var node: Node3D = node_map.get(entity_name)
		if not node:
			continue

		var linked: Array[Node3D] = []

		# 1. prefab_refs - direct entity-name references
		var refs: Array = edata.get("prefab_refs", [])
		for ref_name in refs:
			var target: Node3D = node_map.get(ref_name)
			if target:
				if not linked.has(target):
					linked.append(target)
			else:
				push_warning(
					"LevelImporter: '%s' prefab_ref '%s' not found"
					% [entity_name, ref_name]
				)

		# 2. prefab_ref_keys - metadata fields that are entity references.
		#    Values can be a single entity name (PREFAB_REF) or an array
		#    of entity names (PREFAB_REFS_ARRAY).  Resolve each to NodePaths.
		var ref_keys: Array = edata.get("prefab_ref_keys", [])
		var metadata: Dictionary = edata.get("metadata", {})
		for ref_key in ref_keys:
			var ref_val = metadata.get(ref_key, null)
			if ref_val == null:
				continue

			if ref_val is Array:
				# PREFAB_REFS_ARRAY: resolve each entity name to a NodePath
				var resolved_paths: Array[NodePath] = []
				for entity_ref in ref_val:
					var target: Node3D = node_map.get(entity_ref)
					if target:
						if not linked.has(target):
							linked.append(target)
						resolved_paths.append(node.get_path_to(target))
					else:
						push_warning(
							"LevelImporter: '%s' ref key '%s' entity '%s' not found"
							% [entity_name, ref_key, entity_ref]
						)
				if not resolved_paths.is_empty():
					node.set(ref_key, resolved_paths)
					node.set_meta(StringName("trigger_path_%s" % ref_key), resolved_paths)
			elif ref_val is String:
				# PREFAB_REF: resolve single entity name to a NodePath
				if ref_val == "":
					continue
				var target: Node3D = node_map.get(ref_val)
				if target:
					if not linked.has(target):
						linked.append(target)
					var target_path := node.get_path_to(target)
					node.set(ref_key, target_path)
					node.set_meta(StringName("trigger_path_%s" % ref_key), target_path)
				else:
					push_warning(
						"LevelImporter: '%s' ref key '%s' value '%s' - no entity found"
						% [entity_name, ref_key, ref_val]
					)

		# Reverse links: each target ← this entity
		for target in linked:
			var reverse: Array[Node3D] = []
			if target.has_meta(&"linked_entities"):
				var existing_reverse = target.get_meta(&"linked_entities")
				if existing_reverse is Array:
					for item in existing_reverse:
						if item is Node3D:
							reverse.append(item as Node3D)
			if not reverse.has(node):
				reverse.append(node)
			target.set_meta(&"linked_entities", reverse)


## Create the right node type for an entity.
## Checks entity_scenes mapping first, then falls back to built-in types.
static func _create_entity_node(
	entity_type: String,
	entity_name: String,
	metadata: Dictionary,
	p_entity_map: AnvilEntityMap = null,
) -> Node3D:
	if p_entity_map:
		var scene_res: PackedScene = p_entity_map.get_scene(entity_type)
		if scene_res:
			var node := scene_res.instantiate() as Node3D
			if node:
				node.name = entity_name
				node.scene_file_path = scene_res.resource_path
				return node
			push_warning(
				"LevelImporter: scene for '%s' failed to instantiate" % entity_type
			)

	var node := Node3D.new()
	node.name = entity_name
	return node


static func _make_area(entity_name: String, volume_type: String) -> Area3D:
	var area := Area3D.new()
	area.name = entity_name
	var col := CollisionShape3D.new()
	col.shape = BoxShape3D.new()
	col.name = &"CollisionShape"
	area.add_child(col)
	area.set_meta(&"volume_type", volume_type)
	return area


static func _make_door(entity_name: String, _metadata: Dictionary) -> Node3D:
	var node := Node3D.new()
	node.name = entity_name
	return node

# ---------------------------------------------------------------
#  Lights
# ---------------------------------------------------------------

## Construct lights from sidecar data.
##
## When lights were NOT exported with the scene file (the default and
## recommended workflow), this creates OmniLight3D / SpotLight3D /
## DirectionalLight3D nodes from scratch using the sidecar metadata.
##
## When lights WERE exported, any lights from the scene file are removed
## first to avoid duplicates, then rebuilt from the sidecar (which has
## more accurate range, energy, and color values than what survives the
## FBX/GLTF import round-trip).
static func setup_lights(root: Node3D, lights: Dictionary, p_lights_exported: bool = true) -> void:
	# Remove any lights that came from the scene file to avoid duplicates
	if p_lights_exported:
		var to_remove: Array[Node] = []
		_collect_lights(root, to_remove)
		for node in to_remove:
			node.get_parent().remove_child(node)
			node.queue_free()
		if to_remove.size() > 0:
			print("LevelImporter: removed %d scene-imported lights (rebuilding from sidecar)" % to_remove.size())

	var light_root := Node3D.new()
	light_root.name = &"Lights"
	root.add_child(light_root)
	light_root.owner = root

	for light_name in lights:
		var ldata: Dictionary = lights[light_name]
		var light_type: String = ldata.get("type", "omni")

		var light: Light3D
		match light_type:
			"omni":
				light = OmniLight3D.new()
			"spot":
				light = SpotLight3D.new()
			"directional":
				light = DirectionalLight3D.new()
			_:
				push_warning("LevelImporter: unknown light type '%s' for '%s', defaulting to omni" % [light_type, light_name])
				light = OmniLight3D.new()

		light.name = light_name
		light.shadow_enabled = not light_name.begins_with("NS_")

		# Color (sidecar stores 0.0-1.0 RGB)
		# Reduce saturation - Blender colors can appear over-saturated in Godot's PBR.
		var c: Array = ldata.get("color", [1.0, 1.0, 1.0])
		var raw_color := Color(
			clampf(c[0], 0.0, 1.0),
			clampf(c[1], 0.0, 1.0),
			clampf(c[2], 0.0, 1.0),
		)
		light.light_color = Color.from_hsv(
			raw_color.h,
			raw_color.s * LIGHT_SATURATION_FACTOR,
			raw_color.v,
		)

		# Energy - sidecar field is "energy" (already multiplied by light_energy_factor in exporter)
		var energy: float = ldata.get("energy", 1.0)
		light.light_energy = energy * LIGHT_ENERGY_FACTOR

		# Range + attenuation (omni and spot only)
		var range_val: float = ldata.get("range", 0.0)
		if range_val > 0.0:
			var godot_range := range_val * LIGHT_RANGE_FACTOR
			if light is OmniLight3D:
				(light as OmniLight3D).omni_range = godot_range
				(light as OmniLight3D).omni_attenuation = 0.85
			elif light is SpotLight3D:
				(light as SpotLight3D).spot_range = godot_range
				(light as SpotLight3D).spot_attenuation = 0.85

		# Spot cone angle (Blender exports full cone angle, Godot uses half-angle)
		if light is SpotLight3D and ldata.has("falloff"):
			(light as SpotLight3D).spot_angle = ldata["falloff"] / 2.0

		# Position - convert from Blender Z-up to Godot Y-up
		var pos: Array = ldata.get("position", [0.0, 0.0, 0.0])
		light.position = Vector3(pos[0], pos[2], -pos[1])

		# Rotation - convert from Blender Z-up to Godot Y-up
		var rot: Array = ldata.get("rotation", [0.0, 0.0, 0.0])
		light.rotation_degrees = Vector3(rot[0], rot[2], -rot[1])

		light_root.add_child(light)
		light.owner = root

	print("LevelImporter: created %d lights from sidecar" % lights.size())


## Recursively find all Light3D nodes in the tree (used to remove
## lights that came from the scene file before rebuilding from sidecar).
static func _collect_lights(node: Node, result: Array[Node]) -> void:
	if node is Light3D:
		result.append(node)
	for child in node.get_children():
		_collect_lights(child, result)

# ---------------------------------------------------------------
#  Materials - normal-map safety net
# ---------------------------------------------------------------

## Walk every material on every mesh and ensure it has the correct textures.
##
## When textures were exported with the scene (p_textures_exported = true):
##   - Swaps garbled GLTF/FBX texture copies to originals in textures_dir
##   - Assigns normal maps if missing (safety net)
##
## When textures were NOT exported (p_textures_exported = false):
##   - The scene's materials will have NO textures at all
##   - Uses sidecar material mappings to resolve albedo textures from textures_dir
##   - Assigns normal maps from textures_dir
##   This avoids duplicating textures inside the GLB/FBX when they already
##   exist in your project's textures directory.
##
## The source_format parameter ("fbx", "glb", "gltf", etc.) allows
## format-specific handling. GLTF importers may embed materials differently
## than FBX importers, and material resource_name behaviour can differ.
static func setup_materials(
	root: Node3D,
	p_textures_dir: String,
	p_sidecar_materials: Dictionary = {},
	p_source_format: String = "",
	p_textures_exported: bool = true,
) -> void:
	var mesh_instances := _find_all_mesh_instances(root)
	var any_changed := false
	for mesh_inst in mesh_instances:
		if not mesh_inst.mesh:
			continue
		for surf_idx in range(mesh_inst.mesh.get_surface_count()):
			# Prefer the override material (set by setup_persistent_materials)
			# over the mesh's embedded material
			var mat = mesh_inst.get_surface_override_material(surf_idx)
			var mat_source := "override"
			if not mat:
				mat = mesh_inst.mesh.surface_get_material(surf_idx)
				mat_source = "mesh"
			if not mat is StandardMaterial3D:
				continue
			var std_mat := mat as StandardMaterial3D

			# --- Derive the clean texture base name ---
			# Priority order:
			#   1. Sidecar materials data (most reliable - has original filenames from Blender)
			#   2. Material resource_name (e.g. "IMG_concrete_3.png" - correct but needs cleaning)
			#   3. Albedo texture file path (often garbled by GLTF exporter - last resort)
			var tex_base_name := _extract_texture_base_name(std_mat, p_sidecar_materials, p_source_format)
			if tex_base_name == "":
				continue

			# --- Albedo texture ---
			if not p_textures_exported:
				# Textures were NOT bundled with the scene file.
				# Resolve the albedo from textures_dir using sidecar data.
				if _assign_albedo_from_sidecar(std_mat, tex_base_name, p_textures_dir, p_sidecar_materials):
					any_changed = true
			else:
				# Textures were exported - swap garbled GLTF/FBX copies
				# to the originals in textures_dir if available.
				_swap_albedo_to_original(std_mat, tex_base_name, p_textures_dir)

			# --- Find and assign normal map ---
			if std_mat.normal_enabled and std_mat.normal_texture:
				continue

			# Check sidecar for an explicit normal texture name first
			var normal_path := ""
			var sidecar_normal := _get_sidecar_normal_name(std_mat.resource_name, p_sidecar_materials)
			if sidecar_normal != "":
				var sidecar_normal_base := sidecar_normal.get_basename()
				normal_path = _find_texture_by_name(sidecar_normal_base, p_textures_dir)

			# Fall back to convention: <base_name>_normal
			if normal_path == "":
				normal_path = _find_normal_map_by_name(tex_base_name, p_textures_dir)

			if normal_path == "":
				continue

			var normal_tex = load(normal_path)
			if normal_tex:
				std_mat.normal_enabled = true
				std_mat.normal_texture = normal_tex
				any_changed = true
				# Persist the change if this is a saved .tres material
				if std_mat.resource_path != "":
					ResourceSaver.save(std_mat, std_mat.resource_path)


## Strip the IMG_ prefix and any file extension suffix from a material or
## texture name to get the clean base name (e.g. "IMG_concrete_3.png" -> "concrete_3").
static func _clean_texture_name(raw_name: String) -> String:
	var name := raw_name
	# Strip IMG_ prefix (added by Anvil Level Design in Blender)
	if name.begins_with("IMG_"):
		name = name.substr(4)
	# Strip file extension if present (e.g. ".png", ".jpg")
	var dot := name.rfind(".")
	if dot > 0:
		var ext := name.substr(dot + 1).to_lower()
		if ext in ["png", "jpg", "jpeg", "tga", "bmp", "webp", "tif", "tiff", "exr", "hdr"]:
			name = name.substr(0, dot)
	return name


## Extract a clean texture base name from a material for normal map lookup.
## Uses sidecar data first (most reliable), then material resource_name,
## then albedo texture file path (often garbled by GLTF exporter).
##
## The p_source_format parameter allows format-specific name resolution.
## GLTF imports may store material names differently than FBX imports.
static func _extract_texture_base_name(
	mat: StandardMaterial3D,
	p_sidecar_materials: Dictionary = {},
	p_source_format: String = "",
) -> String:
	# 1. Try sidecar materials data - has the original Blender texture filenames
	#    This is the most reliable path and works identically regardless of
	#    whether the scene was exported as FBX, GLB, or GLTF.
	if p_sidecar_materials.size() > 0:
		# Try matching by material resource_name first
		if mat.resource_name != "":
			var sidecar_entry: Dictionary = p_sidecar_materials.get(mat.resource_name, {})
			if sidecar_entry.has("albedo_base_name"):
				return sidecar_entry["albedo_base_name"]
			if sidecar_entry.has("clean_name"):
				return sidecar_entry["clean_name"]

		# GLTF importer may strip or alter the material resource_name.
		# Try to match by iterating sidecar entries and comparing clean names.
		if p_source_format in ["glb", "gltf"]:
			var mat_clean := _clean_texture_name(mat.resource_name) if mat.resource_name != "" else ""
			for sidecar_key in p_sidecar_materials:
				var entry: Dictionary = p_sidecar_materials[sidecar_key]
				var entry_clean: String = entry.get("clean_name", "")
				if entry_clean != "" and entry_clean == mat_clean:
					if entry.has("albedo_base_name"):
						return entry["albedo_base_name"]
					return entry_clean

	# 2. Material resource_name (e.g. "IMG_concrete_3.png" → "concrete_3")
	#    This is reliable - GLTF/FBX exporters generally preserve material names
	#    even when they rename texture files.
	if mat.resource_name != "":
		return _clean_texture_name(mat.resource_name)

	# 3. Last resort: albedo texture file path
	#    Often garbled by GLTF exporter (e.g. "LevelDesignTest_0.png"),
	#    but may still work for FBX or when textures aren't renamed.
	if mat.albedo_texture:
		var res_path := mat.albedo_texture.resource_path
		if res_path != "" and "::" not in res_path:
			return _clean_texture_name(res_path.get_file())

	return ""


## Look up the normal texture filename from the sidecar materials data.
## Returns the original normal texture filename (e.g. "concrete_3_normal.png")
## or "" if not found.
static func _get_sidecar_normal_name(mat_resource_name: String, p_sidecar_materials: Dictionary) -> String:
	if mat_resource_name == "" or p_sidecar_materials.size() == 0:
		return ""
	var entry: Dictionary = p_sidecar_materials.get(mat_resource_name, {})
	if entry.has("normal_texture"):
		return entry["normal_texture"]

	# GLTF may have altered the resource_name - try fuzzy matching via clean_name
	var mat_clean := _clean_texture_name(mat_resource_name)
	for sidecar_key in p_sidecar_materials:
		var sidecar_entry: Dictionary = p_sidecar_materials[sidecar_key]
		var entry_clean: String = sidecar_entry.get("clean_name", "")
		if entry_clean != "" and entry_clean == mat_clean:
			return sidecar_entry.get("normal_texture", "")

	return ""


## Look up the albedo texture filename from the sidecar materials data.
## Returns the original albedo texture filename (e.g. "concrete_3.png")
## or "" if not found.
static func _get_sidecar_albedo_name(mat_resource_name: String, p_sidecar_materials: Dictionary) -> String:
	if mat_resource_name == "" or p_sidecar_materials.size() == 0:
		return ""
	var entry: Dictionary = p_sidecar_materials.get(mat_resource_name, {})
	if entry.has("albedo_texture"):
		return entry["albedo_texture"]

	# GLTF may have altered the resource_name - try fuzzy matching via clean_name
	var mat_clean := _clean_texture_name(mat_resource_name)
	for sidecar_key in p_sidecar_materials:
		var sidecar_entry: Dictionary = p_sidecar_materials[sidecar_key]
		var entry_clean: String = sidecar_entry.get("clean_name", "")
		if entry_clean != "" and entry_clean == mat_clean:
			return sidecar_entry.get("albedo_texture", "")

	return ""


## Assign an albedo texture to a material from textures_dir using sidecar data.
## Used when the scene was exported WITHOUT textures - the materials have no
## albedo texture, so we resolve it entirely from the sidecar + textures_dir.
## Returns true if a texture was assigned.
static func _assign_albedo_from_sidecar(
	mat: StandardMaterial3D,
	tex_base_name: String,
	p_textures_dir: String,
	p_sidecar_materials: Dictionary,
) -> bool:
	if mat.albedo_texture:
		var existing_path := mat.albedo_texture.resource_path
		if existing_path.begins_with(p_textures_dir):
			return false

	var albedo_path := _find_texture_by_name(tex_base_name, p_textures_dir)

	# If base name didn't work, try the exact sidecar albedo_texture filename
	if albedo_path == "" and p_sidecar_materials.size() > 0:
		var sidecar_albedo := _get_sidecar_albedo_name(mat.resource_name, p_sidecar_materials)
		if sidecar_albedo != "":
			var sidecar_albedo_base := sidecar_albedo.get_basename()
			albedo_path = _find_texture_by_name(sidecar_albedo_base, p_textures_dir)

	if albedo_path == "":
		return false

	var albedo_tex = load(albedo_path)
	if not albedo_tex:
		return false

	mat.albedo_texture = albedo_tex

	# Persist the change if this is a saved .tres material
	if mat.resource_path != "":
		ResourceSaver.save(mat, mat.resource_path)
	return true


## Swap a material's albedo texture to the original from textures_dir
## instead of the GLTF/FBX exporter's renamed copy.
## e.g. "res://ImportedLevels/LevelDesignTest_0.png" → "res://textures/concrete_3.png"
static func _swap_albedo_to_original(mat: StandardMaterial3D, tex_base_name: String, p_textures_dir: String) -> void:
	if not mat.albedo_texture:
		return
	var original_path := _find_texture_by_name(tex_base_name, p_textures_dir)
	if original_path == "":
		return
	# Don't swap if it's already pointing at the right place
	if mat.albedo_texture.resource_path == original_path:
		return
	var original_tex = load(original_path)
	if original_tex:
		mat.albedo_texture = original_tex
		if mat.resource_path != "":
			ResourceSaver.save(mat, mat.resource_path)


## Find a texture file by base name in the textures directory.
## Searches textures root directly.
static func _find_texture_by_name(tex_base_name: String, p_textures_dir: String) -> String:
	for try_ext in ["png", "jpg", "jpeg", "tga", "bmp", "webp"]:
		var candidate := p_textures_dir.path_join(tex_base_name + "." + try_ext)
		if ResourceLoader.exists(candidate):
			return candidate
	return ""


## Search for a normal map matching the given clean texture base name.
## Looks in normals/ subfolder first, then textures root.
static func _find_normal_map_by_name(tex_base_name: String, p_textures_dir: String) -> String:
	var normal_stem := tex_base_name + "_normal"

	# Search locations: normals/ subfolder first, then textures root
	var search_dirs: Array[String] = [
		p_textures_dir.path_join("normals"),
		p_textures_dir,
	]

	for dir in search_dirs:
		# Try common image extensions
		for try_ext in ["png", "jpg", "jpeg", "tga", "bmp", "webp"]:
			var candidate := dir.path_join(normal_stem + "." + try_ext)
			if ResourceLoader.exists(candidate):
				return candidate

	return ""

# ---------------------------------------------------------------
#  Persistent materials
# ---------------------------------------------------------------

## Save each unique material as a .tres file.  On reimport, load
## existing .tres files instead of scene materials, preserving user edits.
## Accepts optional sidecar_materials so that resource_name can be preserved
## on duplicated materials (needed for texture resolution on future reimports).
static func setup_persistent_materials(root: Node3D, p_materials_dir: String, p_sidecar_materials: Dictionary = {}) -> void:
	DirAccess.make_dir_recursive_absolute(p_materials_dir)
	var cache: Dictionary = {} # save_path -> loaded material

	for mesh_inst in _find_all_mesh_instances(root):
		if not mesh_inst.mesh:
			continue
		for surf_idx in range(mesh_inst.mesh.get_surface_count()):
			# Use the mesh material (which setup_materials already textured)
			var mat = mesh_inst.mesh.surface_get_material(surf_idx)
			if not mat:
				continue

			var mat_name := _material_key(mat, surf_idx)
			var save_path := p_materials_dir.path_join(mat_name + ".tres")

			if save_path in cache:
				mesh_inst.set_surface_override_material(surf_idx, cache[save_path])
			elif ResourceLoader.exists(save_path):
				# Load user-edited material - preserves manual tweaks
				var saved := load(save_path)
				if saved:
					cache[save_path] = saved
					mesh_inst.set_surface_override_material(surf_idx, saved)
			else:
				# First import: duplicate the fully-textured material,
				# preserve its resource_name so sidecar matching still
				# works on future reimports, then save as .tres.
				var new_mat = mat.duplicate()
				if mat.resource_name != "":
					new_mat.resource_name = mat.resource_name
				ResourceSaver.save(new_mat, save_path)
				cache[save_path] = new_mat
				mesh_inst.set_surface_override_material(surf_idx, new_mat)


static func _material_key(mat: Material, fallback_idx: int) -> String:
	# Prefer material name, cleaned of IMG_ prefix and file extensions
	if mat.resource_name != "":
		var clean := _clean_texture_name(mat.resource_name)
		if clean != "":
			return clean.validate_node_name()
	# Fall back to albedo texture filename (cleaned)
	if mat is StandardMaterial3D:
		var std := mat as StandardMaterial3D
		if std.albedo_texture and std.albedo_texture.resource_path != "":
			var res_path := std.albedo_texture.resource_path
			# Skip embedded sub-resources
			if "::" not in res_path:
				return _clean_texture_name(res_path.get_file()).validate_node_name()
	return "material_%d" % fallback_idx

# ---------------------------------------------------------------
#  Helpers
# ---------------------------------------------------------------

static func _set_owner_recursive(node: Node, new_owner: Node) -> void:
	for child in node.get_children():
		child.owner = new_owner
		_set_owner_recursive(child, new_owner)


static func _find_all_mesh_instances(root: Node) -> Array[MeshInstance3D]:
	var result: Array[MeshInstance3D] = []
	_collect_mesh_instances(root, result)
	return result


static func _collect_mesh_instances(node: Node, result: Array[MeshInstance3D]) -> void:
	if node is MeshInstance3D:
		result.append(node as MeshInstance3D)
	for child in node.get_children():
		_collect_mesh_instances(child, result)


static func _find_node_by_name(root: Node, target_name: String) -> Node:
	if root.name == target_name:
		return root
	for child in root.get_children():
		var found := _find_node_by_name(child, target_name)
		if found:
			return found
	return null

# ---------------------------------------------------------------
#  Inspector-driven import (when used as a @tool script on a node)
# ---------------------------------------------------------------

func _run_import() -> void:
	if scene_path == "" or sidecar_path == "":
		push_error("LevelImporter: set scene_path and sidecar_path first")
		return

	# Remove previous import children
	for child in get_children():
		remove_child(child)
		child.queue_free()

	var mat_dir := materials_dir
	if mat_dir == "" and scene_path != "":
		mat_dir = scene_path.get_basename() + "_materials"

	var level := build_level(scene_path, sidecar_path, textures_dir, mat_dir, entity_map)
	if not level:
		return

	var scene_owner: Node = get_tree().edited_scene_root if Engine.is_editor_hint() else owner

	# Re-parent all children under ourselves instead of a nested root
	var children: Array[Node] = []
	for child in level.get_children():
		children.append(child)
	for child in children:
		child.owner = null # Clear stale owner before reparenting
		level.remove_child(child)
		add_child(child)
		child.owner = scene_owner
		_set_owner_recursive(child, scene_owner)
	level.queue_free()

	print("LevelImporter: import complete")
