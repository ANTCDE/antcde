# Connect of ANT OS

Connect is the ANTConnect package initialized and available via the `comms` object.

Package: https://www.npmjs.com/package/@antcde/connect-ts

## Initialization

In the Vue application, `connect` is available through the `injectContext` composable.

```typescript
import { injectContext } from "./main.ts";

const { comms } = injectContext();
const { connect } = comms;
```

## Querying Data

Use `connect.tables.queryTables` to fetch data from ANT OS tables.

### Example: Fetching Projects

```typescript
const response = await connect.tables.queryTables({
    tables: [
        {
            name: 'CAG_PPM_PROJECTS', // Table name in ANT OS
            project: projectId,       // Project ID context
            as: 'projects',           // Alias for the response
            columns: [                // Columns to select
                'title',
                'description',
                'lat',
                'lng',
                'status',
                'image_url',
                'details'
            ].map((name: string) => ({ name }))
        }
    ]
});

// Accessing the data
const projects = response.projects.records;
```

## Creating Data

Use `connect.records.createRecord` to add new records. Note that you often need the `tableId` first, which can be obtained by querying the table.

### Example: Creating a Project

```typescript
// 1. Get the table ID
const tableResponse = await connect.tables.queryTables({
    tables: [{
        name: 'CAG_PPM_PROJECTS',
        project: projectId,
        as: 'projects',
        columns: ['*']
    }]
});

const tableId = tableResponse?.projects?.id;

// 2. Create the record
const payload = {
    project: projectId,
    table: tableId,
    record: [{
        title: 'New Project',
        description: 'Description here',
        lat: 52.3,
        lng: 4.9,
        status: 'Planning',
        image_url: '...',
        details: '...'
    }]
};

await connect.records.createRecord(tableId, payload);
```
