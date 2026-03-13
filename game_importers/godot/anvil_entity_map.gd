## Resource that maps Anvil entity type names to Godot PackedScenes.
##
## Create one via the Godot inspector (New Resource → AnvilEntityMap),
## save it as a .tres, then assign it to a LevelImporter's entity_map slot.
## Multiple LevelImporter nodes can share the same map file.
##
## Example entries:
##   "Door"   → res://entities/door.tscn
##   "Lever"  → res://entities/lever.tscn
##   "button" → res://entities/button.tscn

@tool
class_name AnvilEntityMap
extends Resource

## Each entry maps a Blender prefab type name (String) to the
## PackedScene that should be instantiated for it on import.
@export var entries: Array[AnvilEntityMapEntry] = []


## Look up a PackedScene by entity type name.  Returns null if not mapped.
func get_scene(entity_type: String) -> PackedScene:
	for entry in entries:
		if entry.entity_type == entity_type:
			return entry.scene
	return null


## Check whether a mapping exists for the given entity type.
func has_type(entity_type: String) -> bool:
	return get_scene(entity_type) != null
