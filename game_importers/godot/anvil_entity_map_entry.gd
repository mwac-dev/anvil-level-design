## A single entry in an AnvilEntityMap: entity type name → PackedScene.

@tool
class_name AnvilEntityMapEntry
extends Resource

## The entity/prefab type name as defined in Blender (e.g. "Door", "Lever").
@export var entity_type: String = ""

## The Godot scene to instantiate for this entity type.
@export var scene: PackedScene
