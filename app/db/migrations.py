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

            if "upi_id" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN upi_id VARCHAR(100)"
                    )
                )

            if "phone_number" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN phone_number VARCHAR(20)"
                    )
                )

            if "upi_verified" not in user_columns:
                conn.execute(
                    text(
                        "ALTER TABLE users ADD COLUMN upi_verified BOOLEAN NOT NULL DEFAULT FALSE"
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

            if "status" not in settlement_columns:
                conn.execute(
                    text(
                        "ALTER TABLE settlements ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'PENDING'"
                    )
                )
                conn.execute(
                    text(
                        "UPDATE settlements SET status = 'APPROVED' WHERE is_verified = TRUE"
                    )
                )

            if "payment_mode" not in settlement_columns:
                conn.execute(
                    text(
                        "ALTER TABLE settlements ADD COLUMN payment_mode VARCHAR(20)"
                    )
                )

            if "denied_reason" not in settlement_columns:
                conn.execute(
                    text(
                        "ALTER TABLE settlements ADD COLUMN denied_reason VARCHAR(255)"
                    )
                )

        if "rooms" in table_names:
            room_columns = {
                column["name"] for column in inspector.get_columns("rooms")
            }

            if "monthly_budget" not in room_columns:
                conn.execute(
                    text(
                        "ALTER TABLE rooms ADD COLUMN monthly_budget DOUBLE PRECISION"
                    )
                )

            if "category_budgets_json" not in room_columns:
                conn.execute(
                    text(
                        "ALTER TABLE rooms ADD COLUMN category_budgets_json TEXT"
                    )
                )

        conn.commit()
