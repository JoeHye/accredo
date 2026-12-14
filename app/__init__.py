import os
import logging
from flask import Flask, jsonify, redirect, url_for, request
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_login import LoginManager, user_logged_in
from sqlalchemy.exc import SQLAlchemyError
db = SQLAlchemy()
migrate = Migrate()
login_manager = LoginManager()
def create_app(skip_schema_check=False):
    """skip_schema_check: only for migration commands run through Flask-Migrate
    (`flask --app "app:create_app(skip_schema_check=True)" db upgrade`), which must load the app
    before the database is at the Alembic head."""
    from app.database import resolve_database_url, is_sqlite

    app = Flask(__name__)

    logging.basicConfig(level=logging.INFO)
    logger = logging.getLogger(__name__)
    db_url, is_fallback = resolve_database_url()
    if is_fallback:
        logger.info(f"No DATABASE_URL found. Falling back to local SQLite: {db_url}")
    app.config["SQLALCHEMY_DATABASE_URI"] = db_url
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    # Hard cap on any request body (exhibit uploads included); larger requests get 413 before parsing.
    app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB
    if not db_url.startswith("sqlite"):
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 280}
    secret_key = os.environ.get("SECRET_KEY")
    if not secret_key:
        if db_url.startswith("sqlite"):
            secret_key = "dev-secret-key-local-only"
            logger.warning("SECRET_KEY not set; using local-only dev key (SQLite mode).")
        else:
            logger.error("SECRET_KEY is not set but DATABASE_URL points at a non-SQLite database. Refusing to start.")
            raise RuntimeError("SECRET_KEY must be set when DATABASE_URL points at a non-SQLite database.")
    app.config["SECRET_KEY"] = secret_key
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login_page"
    from app import tenancy

    @login_manager.user_loader
    def load_user(user_id):
        from app.models import Users
        try:
            user = db.session.get(Users, int(user_id))
            if user is not None:
                tenancy.set_tenant(db.session, user.id)
            return user
        except Exception as e:
            logger.error(f"Error loading user {user_id}: {str(e)}", exc_info=True)
            return None

    @user_logged_in.connect_via(app)
    def _tenant_on_login(sender, user, **extra):
        tenancy.set_tenant(db.session, user.id)
    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith("/api/"):
            return jsonify({"error": "Unauthorized", "message": "Authentication required"}), 401
        return redirect(url_for("auth.login_page"))
    with app.app_context():
        from app import models as _models  # noqa: F401  (registers every model on db.metadata)
        if is_sqlite(db_url):
            # Local runs and tests: create_all() stays the schema path (no RLS on SQLite).
            try:
                db.create_all()
                logger.info("Database tables initialized successfully (SQLite create_all).")
                # PostgreSQL gets the 91 FR 79690 registry from migration 0005; SQLite from the same file.
                from app.services.registry import seed_if_empty
                seed_if_empty()
            except Exception as e:
                logger.error(f"Failed to initialize database tables: {str(e)}", exc_info=True)
                raise
        elif skip_schema_check:
            logger.warning("Schema check skipped (migration command); not serving requests.")
        else:
            # PostgreSQL: migrations own the schema (RLS, CHECKs); refuse to run unmigrated.
            from app.schema_check import assert_schema_at_head
            try:
                revision = assert_schema_at_head(db.engine)
            except Exception as e:
                logger.error(f"Database schema check failed: {e}")
                raise
            logger.info(f"Database schema at Alembic head {sorted(revision)}.")
    tenancy.init_tenancy(app, db)
    from app.wizard_routes import wizard_bp
    from app.exhibit_routes import exhibit_bp
    from app.auth_routes import auth_bp
    from app.compliance_routes import compliance_bp
    from app.citation_routes import citation_bp
    from app.citation_scan_routes import scan_bp
    from app.grounding import grounding_bp

    app.register_blueprint(wizard_bp)
    app.register_blueprint(compliance_bp)
    app.register_blueprint(citation_bp)
    app.register_blueprint(scan_bp)
    app.register_blueprint(grounding_bp)
    app.register_blueprint(exhibit_bp)
    app.register_blueprint(auth_bp)
    @app.errorhandler(413)
    def request_too_large(e):
        logger.warning(f"Rejected request over MAX_CONTENT_LENGTH: {request.method} {request.path} "
                       f"(Content-Length {request.content_length})")
        message = "The upload is too large. Files must be smaller than 25 MB."
        if request.path.startswith("/api/"):
            return jsonify({"status": "error", "error": message, "code": "file_too_large"}), 413
        return message, 413
    @app.route("/health", methods=["GET"])
    def health_check():
        try:
            db.session.execute(db.text("SELECT 1"))
            return jsonify({"status": "healthy", "database": "connected"}), 200
        except SQLAlchemyError as e:
            # Full error goes to server logs only; the response must not expose connection details.
            logger.error(f"Health check failed - Database unreachable: {str(e)}", exc_info=True)
            return jsonify({
                "status": "unhealthy",
                "error": "Database connection failed"
            }), 503
        except Exception as e:
            logger.error(f"Health check failed with unexpected error: {str(e)}", exc_info=True)
            return jsonify({
                "status": "unhealthy",
                "error": "An unexpected error occurred during health check"
            }), 503
    return app
