from functools import wraps
from flask import abort, flash, redirect, url_for, request
from flask_login import current_user


def get_teacher_batch_ids(user):
    """Return set of batch IDs where user is class coordinator, subject teacher, or timetable faculty."""
    from app.models import Batch, BatchSubject, Timetable
    b_ids = {b.id for b in Batch.query.filter_by(teacher_id=user.id).all()}
    bs_ids = {bs.batch_id for bs in BatchSubject.query.filter_by(teacher_id=user.id).all()}
    tt_ids = {t.batch_id for t in Timetable.query.filter_by(teacher_id=user.id).all()}
    return b_ids | bs_ids | tt_ids


def admin_required(f):
    """Decorator to enforce Admin-only access on routes."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            flash("Please log in to access this page.", "warning")
            return redirect(url_for('auth.login', next=request.url))
        if not current_user.is_admin:
            flash("Access denied: Administrative privileges required.", "danger")
            abort(403)
        return f(*args, **kwargs)
    return decorated_function


def teacher_or_admin_required(f):
    """Decorator to allow Teachers, HODs, and Admins."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            flash("Please log in to access this page.", "warning")
            return redirect(url_for('auth.login', next=request.url))
        if not (current_user.is_admin or current_user.is_hod or current_user.is_teacher):
            flash("Access denied: Staff authorization required.", "danger")
            abort(403)
        return f(*args, **kwargs)
    return decorated_function


def hod_or_admin_required(f):
    """Decorator to enforce HOD or Admin-only access."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            flash("Please log in to access this page.", "warning")
            return redirect(url_for('auth.login', next=request.url))
        if not (current_user.is_admin or current_user.is_hod):
            flash("Access denied: Only HOD or Administrator can perform this action.", "danger")
            abort(403)
        return f(*args, **kwargs)
    return decorated_function


def student_required(f):
    """Decorator to enforce Student-only access on routes."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            flash("Please log in to access this page.", "warning")
            return redirect(url_for('auth.login', next=request.url))
        if not current_user.is_student:
            flash("Access denied: Student access required.", "danger")
            abort(403)
        return f(*args, **kwargs)
    return decorated_function


def check_batch_access(batch, user):
    """Verify if user has permission to view or mark attendance for a batch."""
    if user.is_admin or user.is_hod:
        return True
    if user.is_teacher:
        return batch.id in get_teacher_batch_ids(user)
    return False
