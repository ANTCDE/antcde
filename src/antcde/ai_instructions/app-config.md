## Requirements for `app-config.json` File

The `app-config.json` file is a required configuration file that must be included in the root of your app's build package (ZIP file) when uploading a new version to the ANT Platform Store.

### Required Properties

__1. `version` (string, required)__

- Must be a valid semantic version string (e.g., "1.0.0", "2.1.3")
- Used for version management and validation
- Must follow semantic versioning rules within major versions

__2. `tables` (array, required)__

- Array of table definitions that your app will use

- Each table object must contain:

  - `name` (string): The table name
  - `columns` (array): Array of column definitions

### Column Definition Structure

Each column in a table must have these required properties:

- __`name`__ (string): The column name

- __`type`__ (string): Must be one of the allowed column types:

  - `"integer"`
  - `"text"`
  - `"text-field"`
  - `"boolean"`
  - `"date"`
  - `"link"`
  - `"email"`
  - `"dropdown"`
  - `"document"`
  - `"float"`
  - `"sbscode"`
  - `"table"`
  - `"uuid"`
  - `"table"`

- __`required`__ (boolean): Whether the column is required

### Optional Properties

__`tagline`__ (string, optional)

- A short description or tagline for the app
- If provided, will update the app's tagline in the store

### JSON Validation Rules

- File must be valid JSON format
- All required properties must be present
- Data types must match specifications (strings, arrays, booleans)
- Column types must be from the allowed list
- Table and column names must be strings

### Example `app-config.json`

```json
{
  "version": "1.2.1",
  "tagline": "A powerful project management tool",
  "tables": [
    {
      "name": "projects",
      "columns": [
        {
          "name": "project_name",
          "type": "text",
          "required": true
        },
        {
          "name": "start_date",
          "type": "date",
          "required": false
        },
        {
          "name": "budget",
          "type": "float",
          "required": false
        },
        {
          "name": "is_active",
          "type": "boolean",
          "required": true
        }
      ]
    },
    {
      "name": "tasks",
      "columns": [
        {
          "name": "task_name",
          "type": "text-field",
          "required": true
        },
        {
          "name": "assignee_email",
          "type": "email",
          "required": false
        },
        {
          "name": "priority",
          "type": "dropdown",
          "required": true
        }
      ]
    }
  ]
}
```

### Version Validation Rules

- Version must be specified in the config file
- Cannot upload a version lower than existing versions within the same major version
- Draft versions can have the same number as published versions (for testing)
- System apps can replace existing versions (requires super admin privileges)

### Package Requirements

Your app package must also include:

- `index.html` (required): The main entry point of your app
- `README.md` (optional): App documentation
- `CHANGELOG.md`: version change log. `antcde app deploy` needs release notes: a `### v<version>` entry here, or `--release-notes`

### File Restrictions

- Disallowed file extensions: `php`, `phar`, `sh`, `bash`, `exe`, `bat`
- Allowed extensions include: `html`, `js`, `css`, `json`, `png`, `jpg`, `jpeg`, `gif`, `svg`, fonts, etc.

This configuration defines the data structure your app will work with in the ANT Platform's dynamic table system.
