from datetime import datetime, time
from flask import Blueprint, render_template, redirect, url_for, flash, request, abort
from flask_login import current_user

from app.models import (
    db, Batch, Student, Subject, User, Role,
    LeaveRequest, SubstituteSession, SubstituteRecord
)
from app.routes.attendance import get_ist_now
from app.utils.decorators import hod_or_admin_required, teacher_or_admin_required
from app.utils.audit import log_action

substitute_bp = Blueprint('substitute', __name__)

PERIOD_TIME_RANGES = {
    "Period 1 (09:00 - 10:00 AM)": (time(9, 0), time(10, 0)),
    "Period 2 (10:00 - 11:00 AM)": (time(10, 0), time(11, 0)),
    "Period 3 (11:20 - 12:20 PM)": (time(11, 20), time(12, 20)),
    "Period 4 (12:20 - 01:20 PM)": (time(12, 20), time(13, 20)),
    "Period 5 (02:00 - 03:00 PM)": (time(14, 0), time(15, 0)),
}

PERIOD_SLOTS = list(PERIOD_TIME_RANGES.keys()) + ["Extra / Substitute Slot"]


def _resolve_slot_times(period_slot, start_time_str='', end_time_str=''):
    """Determine start_time and end_time from standard period slots or custom HH:MM inputs."""
    if period_slot in PERIOD_TIME_RANGES:
        return PERIOD_TIME_RANGES[period_slot]
    if start_time_str and end_time_str:
        try:
            st = datetime.strptime(start_time_str.strip(), '%H:%M').time()
            et = datetime.strptime(end_time_str.strip(), '%H:%M').time()
            if st < et:
                return st, et
        except ValueError:
            pass
    return None, None


def _can_access_substitute(sub_sess, user):
    """Allow HOD/Admin full access, or only the specific assigned substitute teacher."""
    if user.is_admin or user.is_hod:
        return True
    if user.is_teacher and sub_sess.substitute_teacher_id == user.id:
        return True
    return False


def check_substitute_marking_window(sub_sess, user):
    """
    Enforce strict time-window & HOD/Admin unlock control on substitute lectures.
    Teachers can mark/edit ONLY during the scheduled date & slot time unless unlocked by HOD/Admin.
    """
    if user.is_admin or user.is_hod:
        return True, "Authorized (Administrator / HOD)"

    if not (user.is_teacher and sub_sess.substitute_teacher_id == user.id):
        return False, "Access Denied: You are not assigned to this substitute lecture."

    if sub_sess.is_unlocked:
        return True, "Unlocked by HOD / Administrator"

    now_ist = get_ist_now()
    today = now_ist.date()

    if sub_sess.session_date < today:
        return False, (
            f"Substitute lecture date ({sub_sess.session_date.strftime('%d-%m-%Y')}) has passed and is locked. "
            "Ask HOD or Admin to unlock this session."
        )
    if sub_sess.session_date > today:
        return False, (
            f"Substitute lecture is scheduled for {sub_sess.session_date.strftime('%d-%m-%Y')}. "
            "Attendance cannot be marked before the scheduled lecture time unless unlocked by HOD or Admin."
        )

    st_time = sub_sess.start_time
    et_time = sub_sess.end_time
    if not st_time or not et_time:
        st_time, et_time = PERIOD_TIME_RANGES.get(sub_sess.period_slot, (None, None))

    if not st_time or not et_time:
        return False, (
            "No scheduled time window is set for this slot. Ask HOD or Admin to unlock this substitute lecture or set its time."
        )

    now_time = now_ist.time()
    time_str = f"{st_time.strftime('%I:%M %p')} - {et_time.strftime('%I:%M %p')}"
    if st_time <= now_time <= et_time:
        return True, f"Active Slot ({time_str})"
    elif now_time < st_time:
        return False, (
            f"Substitute lecture has not started yet. Attendance is allowed only during {sub_sess.period_slot or 'scheduled slot'} "
            f"({time_str}), unless unlocked by HOD or Admin."
        )
    else:
        return False, (
            f"Substitute lecture time window ({time_str}) has ended and is locked. "
            "Ask HOD or Admin to unlock this session."
        )


@substitute_bp.route('/')
@teacher_or_admin_required
def index():
    """
    List substitute/proxy lecture sessions (excluded from student attendance %).
    HOD & Admin see all assignments; teachers see only sessions assigned to them.
    """
    batch_filter = request.args.get('batch_id', type=int)
    start_date_str = request.args.get('start_date', '').strip()
    end_date_str = request.args.get('end_date', '').strip()
    page = request.args.get('page', 1, type=int)

    query = SubstituteSession.query
    if current_user.is_teacher and not (current_user.is_admin or current_user.is_hod):
        query = query.filter(SubstituteSession.substitute_teacher_id == current_user.id)

    if batch_filter:
        query = query.filter_by(batch_id=batch_filter)

    if start_date_str:
        try:
            sd = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            query = query.filter(SubstituteSession.session_date >= sd)
        except ValueError:
            pass

    if end_date_str:
        try:
            ed = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            query = query.filter(SubstituteSession.session_date <= ed)
        except ValueError:
            pass

    pagination = query.order_by(
        SubstituteSession.session_date.desc(),
        SubstituteSession.id.desc()
    ).paginate(page=page, per_page=15, error_out=False)

    slot_window_map = {
        s.id: check_substitute_marking_window(s, current_user)
        for s in pagination.items
    }

    batches = Batch.query.filter_by(status='Active').order_by(Batch.batch_name).all()

    return render_template(
        'substitute/index.html',
        pagination=pagination,
        sessions=pagination.items,
        slot_window_map=slot_window_map,
        batches=batches,
        batch_filter=batch_filter,
        start_date_str=start_date_str,
        end_date_str=end_date_str
    )


@substitute_bp.route('/assign', methods=['GET', 'POST'])
@hod_or_admin_required
def assign():
    """Allow HOD or Admin to assign a substitute teacher (who will mark during slot time or when unlocked)."""
    today_str = get_ist_now().date().strftime('%Y-%m-%d')
    batches = Batch.query.filter_by(status='Active').order_by(Batch.batch_name).all()
    subjects = Subject.query.filter_by(status='Active').order_by(Subject.subject_name).all()
    faculty_list = (
        User.query.join(Role)
        .filter(Role.name.in_(['TEACHER', 'HOD']), User.is_active == True)
        .order_by(User.full_name)
        .all()
    )

    if request.method == 'POST':
        batch_id = request.form.get('batch_id', type=int)
        session_date_str = request.form.get('session_date', today_str).strip()
        period_slot = request.form.get('period_slot', '').strip() or None
        start_time_str = request.form.get('start_time', '').strip()
        end_time_str = request.form.get('end_time', '').strip()
        subject_id = request.form.get('subject_id', type=int) or None
        absent_teacher_id = request.form.get('absent_teacher_id', type=int) or None
        substitute_teacher_id = request.form.get('substitute_teacher_id', type=int) or None
        topic_notes = request.form.get('topic_notes', '').strip() or None
        unlock_now = request.form.get('is_unlocked') == '1'

        if not batch_id or not substitute_teacher_id:
            flash('Please select a Batch and a Substitute Teacher to assign.', 'warning')
            return redirect(url_for('substitute.assign'))

        try:
            session_date = datetime.strptime(session_date_str, '%Y-%m-%d').date()
        except ValueError:
            flash('Invalid date provided.', 'danger')
            return redirect(url_for('substitute.assign'))

        st_time, et_time = _resolve_slot_times(period_slot, start_time_str, end_time_str)
        batch = Batch.query.get_or_404(batch_id)
        sub_teacher = User.query.get_or_404(substitute_teacher_id)

        sub_sess = SubstituteSession(
            batch_id=batch.id,
            subject_id=subject_id,
            session_date=session_date,
            period_slot=period_slot,
            start_time=st_time,
            end_time=et_time,
            absent_teacher_id=absent_teacher_id,
            substitute_teacher_id=sub_teacher.id,
            marked_by_id=current_user.id,
            topic_notes=topic_notes,
            is_unlocked=unlock_now
        )
        db.session.add(sub_sess)
        db.session.commit()

        log_action(
            'ASSIGN_SUBSTITUTE_LECTURE',
            'SUBSTITUTE',
            sub_sess.id,
            None,
            f"Assigned {sub_teacher.full_name} as substitute for {batch.batch_code} on {session_date_str} ({period_slot}) unlocked={unlock_now}"
        )
        flash(
            f"Substitute lecture assigned to {sub_teacher.full_name} for {session_date.strftime('%d-%m-%Y')} ({period_slot or 'Slot'}). "
            + ("Unlocked immediately for marking." if unlock_now else "Teacher can mark during the slot time (or once unlocked by HOD/Admin)."),
            'success'
        )
        return redirect(url_for('substitute.index'))

    return render_template(
        'substitute/assign.html',
        batches=batches,
        subjects=subjects,
        faculty_list=faculty_list,
        period_slots=PERIOD_SLOTS,
        today_str=today_str
    )


@substitute_bp.route('/<int:sub_id>/take', methods=['GET', 'POST'])
@teacher_or_admin_required
def take(sub_id):
    """Allow the assigned Substitute Teacher (during slot time or when unlocked) or HOD/Admin to mark attendance."""
    sub_sess = SubstituteSession.query.get_or_404(sub_id)
    if not _can_access_substitute(sub_sess, current_user):
        flash('Access Denied: Only the assigned substitute teacher, HOD, or Admin can mark this lecture.', 'danger')
        abort(403)

    if sub_sess.is_marked:
        flash('Attendance has already been marked for this substitute lecture.', 'info')
        return redirect(url_for('substitute.view', sub_id=sub_sess.id))

    is_marking_allowed, lock_reason = check_substitute_marking_window(sub_sess, current_user)

    students_data = []
    for st in sub_sess.batch.get_enrolled_students():
        is_leave = LeaveRequest.is_student_on_approved_leave(st.id, sub_sess.session_date)
        students_data.append({
            'student': st,
            'is_approved_leave': is_leave
        })

    if request.method == 'POST':
        if not is_marking_allowed:
            flash(f"Submission Blocked: {lock_reason}", 'danger')
            return redirect(url_for('substitute.take', sub_id=sub_sess.id))

        if not students_data:
            flash('No active students enrolled in this batch.', 'warning')
            return redirect(url_for('substitute.index'))

        notes = request.form.get('topic_notes', '').strip()
        if notes:
            sub_sess.topic_notes = notes
        sub_sess.marked_by_id = current_user.id

        present_count = 0
        absent_count = 0
        leave_count = 0

        for item in students_data:
            st = item['student']
            status_val = request.form.get(f"status_{st.id}", 'Present')
            if status_val not in ['Present', 'Absent', 'Leave']:
                status_val = 'Present'

            db.session.add(SubstituteRecord(
                substitute_session_id=sub_sess.id,
                student_id=st.id,
                status=status_val,
                remarks=request.form.get(f"remarks_{st.id}", '').strip() or None
            ))

            if status_val == 'Present':
                present_count += 1
            elif status_val == 'Absent':
                absent_count += 1
            else:
                leave_count += 1

        db.session.commit()
        log_action(
            'MARK_SUBSTITUTE_LECTURE',
            'SUBSTITUTE',
            sub_sess.id,
            None,
            f"Marked substitute lecture #{sub_sess.id} by {current_user.full_name}: {present_count} P, {absent_count} A, {leave_count} L"
        )
        flash(
            f"Substitute attendance marked ({present_count} Present, {absent_count} Absent, {leave_count} Leave). "
            "Note: Excluded from student attendance percentages.",
            'success'
        )
        return redirect(url_for('substitute.view', sub_id=sub_sess.id))

    return render_template(
        'substitute/take.html',
        sub_session=sub_sess,
        students_data=students_data,
        is_marking_allowed=is_marking_allowed,
        lock_reason=lock_reason
    )


@substitute_bp.route('/mark', methods=['GET', 'POST'])
@hod_or_admin_required
def mark():
    """Allow HOD or Admin to record & mark a substitute lecture directly (excluded from student %)."""
    today_str = get_ist_now().date().strftime('%Y-%m-%d')
    selected_batch_id = request.args.get('batch_id', type=int) or request.form.get('batch_id', type=int)
    selected_date_str = request.args.get('session_date', today_str) or request.form.get('session_date', today_str)

    try:
        session_date = datetime.strptime(selected_date_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        session_date = get_ist_now().date()
        selected_date_str = today_str

    batches = Batch.query.filter_by(status='Active').order_by(Batch.batch_name).all()
    if not selected_batch_id and len(batches) == 1:
        selected_batch_id = batches[0].id

    subjects = Subject.query.filter_by(status='Active').order_by(Subject.subject_name).all()
    faculty_list = (
        User.query.join(Role)
        .filter(Role.name.in_(['TEACHER', 'HOD']), User.is_active == True)
        .order_by(User.full_name)
        .all()
    )

    selected_batch = None
    students_data = []
    if selected_batch_id:
        selected_batch = Batch.query.get(selected_batch_id)
        if selected_batch:
            for st in selected_batch.get_enrolled_students():
                is_leave = LeaveRequest.is_student_on_approved_leave(st.id, session_date)
                students_data.append({
                    'student': st,
                    'is_approved_leave': is_leave
                })

    if request.method == 'POST':
        if not selected_batch:
            flash('Please select a valid Batch to record substitute lecture attendance.', 'warning')
            return redirect(url_for('substitute.mark'))

        if not students_data:
            flash('No active students enrolled in this batch.', 'warning')
            return redirect(url_for('substitute.mark', batch_id=selected_batch.id, session_date=selected_date_str))

        subject_id = request.form.get('subject_id', type=int) or None
        period_slot = request.form.get('period_slot', '').strip() or None
        start_time_str = request.form.get('start_time', '').strip()
        end_time_str = request.form.get('end_time', '').strip()
        st_time, et_time = _resolve_slot_times(period_slot, start_time_str, end_time_str)
        absent_teacher_id = request.form.get('absent_teacher_id', type=int) or None
        substitute_teacher_id = request.form.get('substitute_teacher_id', type=int) or None
        topic_notes = request.form.get('topic_notes', '').strip() or request.form.get('session_remarks', '').strip() or None

        sub_sess = SubstituteSession(
            batch_id=selected_batch.id,
            subject_id=subject_id,
            session_date=session_date,
            period_slot=period_slot,
            start_time=st_time,
            end_time=et_time,
            absent_teacher_id=absent_teacher_id,
            substitute_teacher_id=substitute_teacher_id,
            marked_by_id=current_user.id,
            topic_notes=topic_notes
        )
        db.session.add(sub_sess)
        db.session.flush()

        present_count = 0
        absent_count = 0
        leave_count = 0

        for item in students_data:
            st = item['student']
            status_val = request.form.get(f"status_{st.id}", 'Present')
            if status_val not in ['Present', 'Absent', 'Leave']:
                status_val = 'Present'

            db.session.add(SubstituteRecord(
                substitute_session_id=sub_sess.id,
                student_id=st.id,
                status=status_val,
                remarks=request.form.get(f"remarks_{st.id}", '').strip() or None
            ))

            if status_val == 'Present':
                present_count += 1
            elif status_val == 'Absent':
                absent_count += 1
            else:
                leave_count += 1

        db.session.commit()
        log_action(
            'MARK_SUBSTITUTE_LECTURE',
            'SUBSTITUTE',
            sub_sess.id,
            None,
            f"Substitute lecture for {selected_batch.batch_code} ({selected_date_str}): {present_count} P, {absent_count} A, {leave_count} L"
        )
        flash(
            f"Substitute lecture attendance saved ({present_count} Present, {absent_count} Absent, {leave_count} Leave). "
            "Note: This proxy record is NOT counted in student attendance percentages.",
            'success'
        )
        return redirect(url_for('substitute.view', sub_id=sub_sess.id))

    return render_template(
        'substitute/mark.html',
        batches=batches,
        subjects=subjects,
        faculty_list=faculty_list,
        period_slots=PERIOD_SLOTS,
        selected_batch_id=selected_batch_id,
        selected_batch=selected_batch,
        selected_date_str=selected_date_str,
        today_str=today_str,
        students_data=students_data
    )


@substitute_bp.route('/<int:sub_id>')
@teacher_or_admin_required
def view(sub_id):
    """View details of a substitute/proxy lecture session."""
    sub_sess = SubstituteSession.query.get_or_404(sub_id)
    if not _can_access_substitute(sub_sess, current_user):
        flash('Access Denied: You are not assigned to this substitute lecture.', 'danger')
        abort(403)

    if not sub_sess.is_marked:
        return redirect(url_for('substitute.take', sub_id=sub_sess.id))

    is_marking_allowed, lock_reason = check_substitute_marking_window(sub_sess, current_user)
    records = (
        SubstituteRecord.query.filter_by(substitute_session_id=sub_sess.id)
        .join(Student)
        .order_by(Student.roll_number)
        .all()
    )
    return render_template(
        'substitute/view.html',
        sub_session=sub_sess,
        records=records,
        is_marking_allowed=is_marking_allowed,
        lock_reason=lock_reason
    )


@substitute_bp.route('/<int:sub_id>/edit', methods=['GET', 'POST'])
@teacher_or_admin_required
def edit(sub_id):
    """Allow assigned substitute teacher (only in slot time or when unlocked) or HOD/Admin to edit a substitute session."""
    sub_sess = SubstituteSession.query.get_or_404(sub_id)
    if not _can_access_substitute(sub_sess, current_user):
        flash('Access Denied: You are not authorized to edit this substitute lecture.', 'danger')
        abort(403)

    if not sub_sess.is_marked:
        return redirect(url_for('substitute.take', sub_id=sub_sess.id))

    allowed, lock_reason = check_substitute_marking_window(sub_sess, current_user)
    if not allowed:
        flash(f"Editing Locked: {lock_reason}", 'danger')
        return redirect(url_for('substitute.view', sub_id=sub_sess.id))

    records = (
        SubstituteRecord.query.filter_by(substitute_session_id=sub_sess.id)
        .join(Student)
        .order_by(Student.roll_number)
        .all()
    )
    subjects = Subject.query.filter_by(status='Active').order_by(Subject.subject_name).all()
    faculty_list = (
        User.query.join(Role)
        .filter(Role.name.in_(['TEACHER', 'HOD']), User.is_active == True)
        .order_by(User.full_name)
        .all()
    )

    if request.method == 'POST':
        if current_user.is_admin or current_user.is_hod:
            sub_sess.subject_id = request.form.get('subject_id', type=int) or None
            period_slot = request.form.get('period_slot', '').strip() or None
            sub_sess.period_slot = period_slot
            st_time, et_time = _resolve_slot_times(
                period_slot,
                request.form.get('start_time', '').strip(),
                request.form.get('end_time', '').strip()
            )
            sub_sess.start_time = st_time
            sub_sess.end_time = et_time
            sub_sess.absent_teacher_id = request.form.get('absent_teacher_id', type=int) or None
            sub_sess.substitute_teacher_id = request.form.get('substitute_teacher_id', type=int) or None
        sub_sess.topic_notes = request.form.get('topic_notes', '').strip() or None
        sub_sess.updated_at = datetime.utcnow()

        for rec in records:
            new_status = request.form.get(f"status_{rec.student_id}")
            if new_status in ['Present', 'Absent', 'Leave']:
                rec.status = new_status
            rec.remarks = request.form.get(f"remarks_{rec.student_id}", '').strip() or None

        db.session.commit()
        log_action('EDIT_SUBSTITUTE_LECTURE', 'SUBSTITUTE', sub_sess.id, None, f"Updated substitute session #{sub_sess.id}")
        flash('Substitute lecture session updated successfully.', 'success')
        return redirect(url_for('substitute.view', sub_id=sub_sess.id))

    return render_template(
        'substitute/edit.html',
        sub_session=sub_sess,
        records=records,
        subjects=subjects,
        faculty_list=faculty_list,
        period_slots=PERIOD_SLOTS
    )


@substitute_bp.route('/<int:sub_id>/toggle-unlock', methods=['POST'])
@hod_or_admin_required
def toggle_unlock(sub_id):
    """Allow HOD or Admin to unlock or lock a substitute lecture for the assigned substitute teacher."""
    sub_sess = SubstituteSession.query.get_or_404(sub_id)
    action = request.form.get('action', 'unlock').strip()
    sub_sess.is_unlocked = (action == 'unlock')
    db.session.commit()

    if sub_sess.is_unlocked:
        log_action('UNLOCK_SUBSTITUTE_LECTURE', 'SUBSTITUTE', sub_sess.id, None, f"Unlocked substitute lecture #{sub_sess.id}")
        flash('Substitute lecture unlocked! Assigned teacher can now mark or edit attendance anytime.', 'success')
    else:
        log_action('LOCK_SUBSTITUTE_LECTURE', 'SUBSTITUTE', sub_sess.id, None, f"Locked substitute lecture #{sub_sess.id}")
        flash('Substitute lecture locked back to its scheduled slot time.', 'info')

    return redirect(request.referrer or url_for('substitute.index'))


@substitute_bp.route('/<int:sub_id>/delete', methods=['POST'])
@hod_or_admin_required
def delete(sub_id):
    """Permanently delete a substitute lecture record."""
    sub_sess = SubstituteSession.query.get_or_404(sub_id)
    batch_code = sub_sess.batch.batch_code if sub_sess.batch else str(sub_sess.batch_id)
    sess_date_str = sub_sess.session_date.strftime('%d-%m-%Y')
    db.session.delete(sub_sess)
    db.session.commit()
    log_action('DELETE_SUBSTITUTE_LECTURE', 'SUBSTITUTE', sub_id, None, f"Deleted substitute lecture for {batch_code} on {sess_date_str}")
    flash(f'Substitute lecture record for {batch_code} ({sess_date_str}) deleted.', 'info')
    return redirect(url_for('substitute.index'))
