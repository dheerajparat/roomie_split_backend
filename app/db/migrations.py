from sqlalchemy import inspect, text

from app.db.session import engine


def run_startup_migrations() -> None:
    with engine.connect() as conn:
        inspector = inspect(conn)
        table_names = set(inspector.get_table_names())

        if "users" in table_names:
            user_columns = {
                column["name"] for column in inspector.get_columns("users")
            }

            if "reset_password_token_hash" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN reset_password_token_hash VARCHAR(64)"
                    )
                )

            if "reset_password_expires_at" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN reset_password_expires_at TIMESTAMP"
                    )
                )

        if "settlements" in table_names:
            settlement_columns = {
                column["name"] for column in inspector.get_columns("settlements")
            }

            if "is_verified" not in settlement_columns:
                conn.execute(
                    text(
                        "ALTER TABLE settlements ADD COLUMN is_verified BOOLEAN NOT NULL DEFAULT FALSE"
                    )
                )

            if "verified_by_id" not in settlement_columns:
                conn.execute(
                    text(
                        "ALTER TABLE settlements ADD COLUMN verified_by_id INTEGER REFERENCES users(id)"
                    )
                )

            if "verified_at" not in settlement_columns:
                conn.execute(
                    text(
                        "ALTER TABLE settlements ADD COLUMN verified_at TIMESTAMP"
                    )
                )

        conn.commit()
