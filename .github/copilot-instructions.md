# GitHub Copilot Guidelines

## General

- This is a Rust CLI project. Always follow idiomatic Rust practices.
- Prefer clarity and readability over cleverness.
- Always handle errors properly — avoid `.unwrap()` in production code, prefer `?` or proper error handling with `Result`.
- Write code that is testable and modular.

## Language & Frameworks

- Language: **Rust**
- CLI parsing: **clap v4** (using the `derive` feature)
- Serialization: **serde / serde_json**

## Code Style

- Follow the official [Rust API Guidelines](https://rust-lang.github.io/api-guidelines/).
- Use `snake_case` for variables and functions.
- Use `PascalCase` for structs, enums, and traits.
- Keep functions small and focused on a single responsibility.
- Add documentation comments (`///`) to public functions and structs.

## Commit Messages

All commit messages **must** follow the [Conventional Commits](https://www.conventionalcommits.org/) standard.

### Format

```
<type>(<scope>): <short description>

[optional body]

[optional footer]
```

### Types

| Type       | Description                                              |
|------------|----------------------------------------------------------|
| `feat`     | A new feature                                            |
| `fix`      | A bug fix                                                |
| `docs`     | Documentation changes only                               |
| `style`    | Formatting, missing semicolons, etc. (no logic change)   |
| `refactor` | Code change that is neither a fix nor a feature          |
| `test`     | Adding or updating tests                                 |
| `chore`    | Build process, dependency updates, tooling               |
| `perf`     | Performance improvements                                 |

### Examples

```
feat(cli): add --device argument to filter by device name
fix(lsblk): handle missing block device gracefully
docs(readme): update usage section with new flags
chore(deps): update clap to 4.5.60
```

### Rules

- Use the **imperative mood** in the short description (e.g. "add" not "added").
- Keep the short description under **72 characters**.
- Do **not** end the short description with a period.
- Reference issues or PRs in the footer when applicable (e.g. `Closes #12`).