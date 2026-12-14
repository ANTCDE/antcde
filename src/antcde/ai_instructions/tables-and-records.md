# Tables and records

There are tables on license level, but also on project level.


## Column Property Definitions

### `type`
Defines the data type of the column.  
Examples: `string`, `integer`, `float`, `boolean`, `date`, `datetime`, `json`, `relation`.

---

### `is_unique`
Indicates whether the value in this column must be unique within the table.  
Used for business rules and database-level uniqueness constraints.

---

### `required`
Specifies whether the field must be provided when creating or updating a record.  
Used for validation and user-interface form enforcement.

---

### `default_value`
The value automatically assigned when no explicit value is provided.  
Useful for initializing fields (e.g., `"0"`, `"unknown"`).

---

### `options_value`
An array of allowed values for this column.  
Used for enums, dropdown selections, or predefined categories.

---

### `order`
Determines the display order of the column in forms, grids, tables, and exports.  
Lower numbers appear earlier.

---

### `table`
A reference to the parent table this column belongs to.  
Used in relational mapping or schema definition.

---

### `hint`
A short helper text explaining how the field should be used or what data it expects.  
Displayed as tooltips or inline descriptions in user interfaces.

---

### `field_name`
A human-friendly label shown in the UI.  
Different from the technical column name.  
Example: internal `projectname` → display `"Project Name"`.




## App configuration file

in the app config file, there is a `tables` array. This array contains the tables that need to be activated on ANT when the app is installed.
When updating the app data structure, update this config file as well.

The table array contains objects with the following properties:

```json
{
"version": "1.0.0",
  "tables": [
    {
      "name": "CAG_URBAN_SYMPH_PROCESSES",
      "columns": [
        {
          "name": "node_id",
          "type": "text",
          "required": true
        },
        {
          "name": "video_id",
          "type": "text",
          "required": false
        },
        {
          "name": "image_id",
          "type": "text",
          "required": false
        },
        {
          "name": "name",
          "type": "text",
          "required": true
        }
      ]
    }
  ]
}
```