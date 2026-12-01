from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, abort
from flask_login import login_required, current_user
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from calendar import monthrange
from sqlalchemy import or_

from app.models import (
    db, Batch, Student, Subject, BatchStudent, BatchSubject,
    AttendanceSession, AttendanceRecord, LeaveRequest, User,
    AttendanceUnlock, Timetable
)
from app.utils.decorators import teacher_or_admin_required, check_batch_access, get_teacher_batch_ids
from app.utils.audit import log_action

attendance_bp = Blueprint('attendance', __name__)


def get_ist_now():
    """Return current datetime in Asia/Kolkata (IST) for lecture schedule checks."""
    try:
        return datetime.now(ZoneInfo("Asia/Kolkata"))
    except Exception:
        return datetime.utcnow() + timedelta(hours=5, minutes=30)


def check_teacher_marking_window(batch_id, subject_id, session_date, user):
    """
    Check if a teacher is allowed to mark/re-edit attendance for batch, subject, date.
    Admin & HOD always have unrestricted master access.
    """
    if user.is_admin or user.is_hod:
        return True, "Authorized (Administrator / HOD)"

    # 1. Subject Assignment Check FIRST: Is teacher assigned to this subject?
    is_assigned = (
        BatchSubject.query.filter_by(batch_id=batch_id, subject_id=subject_id, teacher_id=user.id).first() is not None
        or Timetable.query.filter_by(batch_id=batch_id, subject_id=subject_id, teacher_id=user.id).first() is not None
    )
    if not is_assigned:
        return False, "Access Denied: You are not authorized to mark attendance for this subject."

    # 2. Check if unlocked by Admin/HOD (allows past/range dates & outside lecture hour for assigned teacher)
    if AttendanceUnlock.is_slot_unlocked(batch_id, subject_id, session_date):
        return True, "Session unlocked by Administrator"

    # 3. Date check: Must be today's date (IST)
    now_ist = get_ist_now()
    today = now_ist.date()
    if session_date != today:
        if session_date < today:
            return False, f"Attendance window for {session_date.strftime('%d-%m-%Y')} has closed. Only Admin or HOD can unlock past attendance."
        else:
            return False, "Attendance cannot be marked for future dates."

    # 4. Timetable time slot check
    today_day = now_ist.strftime('%A')
    slots = Timetable.query.filter_by(
        batch_id=batch_id,
        subject_id=subject_id,
        teacher_id=user.id,
        day_of_week=today_day
    ).all()

    if not slots:
        any_slot = Timetable.query.filter_by(batch_id=batch_id, subject_id=subject_id, day_of_week=today_day).first()
        if any_slot:
            teacher_name = any_slot.teacher.full_name if any_slot.teacher else 'another faculty'
            return False, f"According to today's timetable, this lecture is scheduled for {teacher_name}."
        return False, f"According to the official timetable, you do not have a scheduled lecture for this subject on {today_day}."

    now_time = now_ist.time()
    for s in slots:
        if s.start_time <= now_time <= s.end_time:
            return True, "Active Lecture Slot"

    slot_strs = [f"{s.start_time.strftime('%I:%M %p')} - {s.end_time.strftime('%I:%M %p')}" for s in slots]
    earliest = min(s.start_time for s in slots)
    if now_time < earliest:
        return False, f"Lecture has not started yet. You can mark/edit attendance during your scheduled lecture hour ({', '.join(slot_strs)})."
    else:
        return False, f"Lecture time window ({', '.join(slot_strs)}) has elapsed and is locked. Please request HOD or Admin to unlock this session."


# ==========================================
# 1. MAIN ATTENDANCE MARKING SCREEN
# ==========================================

@attendance_bp.route('/mark', methods=['GET', 'POST'])
@teacher_or_admin_required
def mark():
    today_str = get_ist_now().date().strftime('%Y-%m-%d')
    selected_batch_id = request.args.get('batch_id', type=int) or request.form.get('batch_id', type=int)
    selected_subject_id = request.args.get('subject_id', type=int) or request.form.get('subject_id', type=int)
    selected_date_str = request.args.get('session_date', today_str) or request.form.get('session_date', today_str)

    try:
        session_date = datetime.strptime(selected_date_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        session_date = get_ist_now().date()
        selected_date_str = today_str

    # Restrict batches for teachers
    if current_user.is_teacher and not (current_user.is_admin or current_user.is_hod):
        all_teacher_batch_ids = get_teacher_batch_ids(current_user)
        batches = Batch.query.filter(Batch.id.in_(all_teacher_batch_ids) if all_teacher_batch_ids else False, Batch.status == 'Active').order_by(Batch.batch_name).all()
    else:
        batches = Batch.query.filter_by(status='Active').order_by(Batch.batch_name).all()

    # Restrict subjects for teachers
    if current_user.is_teacher and not (current_user.is_admin or current_user.is_hod):
        bs_subjs = {bs.subject_id for bs in BatchSubject.query.filter_by(teacher_id=current_user.id).all()}
        tt_subjs = {t.subject_id for t in Timetable.query.filter_by(teacher_id=current_user.id).all() if t.subject_id}
        allowed_subj_ids = bs_subjs | tt_subjs
        if selected_batch_id:
            batch_bs_subjs = {bs.subject_id for bs in BatchSubject.query.filter_by(batch_id=selected_batch_id, teacher_id=current_user.id).all()}
            batch_tt_subjs = {t.subject_id for t in Timetable.query.filter_by(batch_id=selected_batch_id, teacher_id=current_user.id).all() if t.subject_id}
            if batch_bs_subjs or batch_tt_subjs:
                allowed_subj_ids = batch_bs_subjs | batch_tt_subjs
        subjects = Subject.query.filter(Subject.id.in_(allowed_subj_ids), Subject.status == 'Active').order_by(Subject.subject_name).all()
    else:
        subjects = Subject.query.filter_by(status='Active').order_by(Subject.subject_name).all()

    selected_batch = None
    existing_session = None
    students_data = []
    is_marking_allowed = True
    lock_reason = ""
    is_unlocked = False

    if selected_batch_id and selected_subject_id:
        is_unlocked = AttendanceUnlock.is_slot_unlocked(selected_batch_id, selected_subject_id, session_date)

    if selected_batch_id:
        selected_batch = Batch.query.get(selected_batch_id)
        if selected_batch and not check_batch_access(selected_batch, current_user):
            flash('You do not have authorization to mark attendance for this batch.', 'danger')
            abort(403)

        # Check teacher marking time & subject window
        if selected_subject_id and current_user.is_teacher and not (current_user.is_admin or current_user.is_hod):
            is_marking_allowed, lock_reason = check_teacher_marking_window(selected_batch_id, selected_subject_id, session_date, current_user)

        # Check if attendance is already marked for this batch + date + subject
        if selected_subject_id:
            existing_session = AttendanceSession.query.filter_by(
                batch_id=selected_batch_id,
                subject_id=selected_subject_id,
                session_date=session_date
            ).first()

        # Load enrolled active students
        if selected_batch:
            enrolled = selected_batch.get_enrolled_students()
            for st in enrolled:
                # Check for approved leave on this date
                is_leave = LeaveRequest.is_student_on_approved_leave(st.id, session_date)
                students_data.append({
                    'student': st,
                    'is_approved_leave': is_leave,
                    'default_status': 'Leave' if is_leave else None
                })

    # POST REQUEST: Commit attendance records
    if request.method == 'POST':
        if not selected_batch_id or not selected_subject_id or not selected_date_str:
            flash('Please select Batch, Subject, and Date to mark attendance.', 'warning')
            return redirect(url_for('attendance.mark', batch_id=selected_batch_id, subject_id=selected_subject_id, session_date=selected_date_str))

        # Enforce teacher time slot and subject lock
        if current_user.is_teacher and not (current_user.is_admin or current_user.is_hod):
            allowed, reason = check_teacher_marking_window(selected_batch_id, selected_subject_id, session_date, current_user)
            if not allowed:
                flash(f"Submission Blocked: {reason}", 'danger')
                return redirect(url_for('attendance.mark', batch_id=selected_batch_id, subject_id=selected_subject_id, session_date=selected_date_str))

        # Check duplicate
        if existing_session:
            flash(f"Attendance has already been marked for this batch, date and subject by {existing_session.marked_by.full_name}.", 'danger')
            return redirect(url_for('attendance.mark', batch_id=selected_batch_id, subject_id=selected_subject_id, session_date=selected_date_str))

        if not students_data:
            flash('No active students enrolled in this batch to mark attendance for.', 'warning')
            return redirect(url_for('attendance.mark', batch_id=selected_batch_id, subject_id=selected_subject_id, session_date=selected_date_str))

        # Create session
        new_session = AttendanceSession(
            batch_id=selected_batch_id,
            subject_id=selected_subject_id,
            session_date=session_date,
            marked_by_id=current_user.id,
            remarks=request.form.get('session_remarks', '').strip() or None
        )
        db.session.add(new_session)
        db.session.flush()

        # Create records
        present_count = 0
        absent_count = 0
        leave_count = 0

        for item in students_data:
            st = item['student']
            status_val = request.form.get(f"status_{st.id}", 'Present')
            if status_val not in ['Present', 'Absent', 'Leave']:
                status_val = 'Present'

            rec = AttendanceRecord(
                session_id=new_session.id,
                student_id=st.id,
                status=status_val,
                remarks=request.form.get(f"remarks_{st.id}", '').strip() or None
            )
            db.session.add(rec)

            if status_val == 'Present':
                present_count += 1
            elif status_val == 'Absent':
                absent_count += 1
            else:
                leave_count += 1

        db.session.commit()

        log_action(
            'MARK_ATTENDANCE',
            'ATTENDANCE',
            new_session.id,
            None,
            f"Marked Batch {selected_batch.batch_code} ({session_date}): {present_count} P, {absent_count} A, {leave_count} L"
        )

        flash(f"Attendance marked successfully for {selected_batch.batch_name}! (Present: {present_count}, Absent: {absent_count}, Leave: {leave_count})", 'success')
        return redirect(url_for('attendance.history', batch_id=selected_batch_id, subject_id=selected_subject_id, start_date=selected_date_str, end_date=selected_date_str))

    active_unlock_groups = []
    if current_user.is_admin or current_user.is_hod:
        active_rows = AttendanceUnlock.query.filter_by(is_active=True).order_by(AttendanceUnlock.session_date.asc()).all()
        grouped = {}
        for u in active_rows:
            key = (u.batch_id, u.subject_id)
            if key not in grouped:
                grouped[key] = {
                    'batch': u.batch,
                    'subject': u.subject,
                    'min_date': u.session_date,
                    'max_date': u.session_date,
                    'days_count': 1,
                    'unlocked_by': u.unlocked_by.full_name if u.unlocked_by else 'Admin/HOD',
                    'reason': u.reason
                }
            else:
                g = grouped[key]
                if u.session_date < g['min_date']:
                    g['min_date'] = u.session_date
                if u.session_date > g['max_date']:
                    g['max_date'] = u.session_date
                g['days_count'] += 1
                if u.reason:
                    g['reason'] = u.reason
        active_unlock_groups = sorted(
            grouped.values(),
            key=lambda x: (x['batch'].batch_code if x['batch'] else '', x['subject'].subject_code if x['subject'] else '')
        )

    return render_template(
        'attendance/mark.html',
        batches=batches,
        subjects=subjects,
        selected_batch_id=selected_batch_id,
        selected_subject_id=selected_subject_id,
        selected_date_str=selected_date_str,
        selected_batch=selected_batch,
        existing_session=existing_session,
        students_data=students_data,
        today_str=today_str,
        is_marking_allowed=is_marking_allowed,
        lock_reason=lock_reason,
        is_unlocked=is_unlocked,
        active_unlock_groups=active_unlock_groups
    )


# ==========================================
# 2. VIEW ATTENDANCE SESSION
# ==========================================

@attendance_bp.route('/session/<int:session_id>')
@teacher_or_admin_required
def view_session(session_id):
    session_obj = AttendanceSession.query.get_or_404(session_id)
    if not check_batch_access(session_obj.batch, current_user):
        flash('You are not authorized to view this session.', 'danger')
        abort(403)

    records = AttendanceRecord.query.filter_by(session_id=session_obj.id)\
        .join(Student).order_by(Student.roll_number).all()

    is_unlocked = AttendanceUnlock.is_slot_unlocked(session_obj.batch_id, session_obj.subject_id, session_obj.session_date)

    return render_template('attendance/view_session.html', session=session_obj, records=records, is_unlocked=is_unlocked)


# ==========================================
# 3. EDIT ATTENDANCE SESSION
# ==========================================

@attendance_bp.route('/session/<int:session_id>/edit', methods=['GET', 'POST'])
@teacher_or_admin_required
def edit_session(session_id):
    session_obj = AttendanceSession.query.get_or_404(session_id)
    if not check_batch_access(session_obj.batch, current_user):
        flash('You are not authorized to edit this session.', 'danger')
        abort(403)

    # Restrict teacher re-editing to their lecture time slot unless unlocked by Admin/HOD
    if current_user.is_teacher and not (current_user.is_admin or current_user.is_hod):
        allowed, reason = check_teacher_marking_window(session_obj.batch_id, session_obj.subject_id, session_obj.session_date, current_user)
        if not allowed:
            flash(f"Editing Locked: {reason}", 'danger')
            return redirect(url_for('attendance.view_session', session_id=session_obj.id))

    records = AttendanceRecord.query.filter_by(session_id=session_obj.id)\
        .join(Student).order_by(Student.roll_number).all()

    if request.method == 'POST':
        changes_log = []
        for rec in records:
            new_status = request.form.get(f"status_{rec.student_id}")
            new_remarks = request.form.get(f"remarks_{rec.student_id}", '').strip() or None

            if new_status in ['Present', 'Absent', 'Leave'] and new_status != rec.status:
                old_status = rec.status
                rec.status = new_status
                changes_log.append(f"{rec.student.student_name}: {old_status} -> {new_status}")

            rec.remarks = new_remarks

        session_obj.remarks = request.form.get('session_remarks', '').strip() or None
        session_obj.updated_at = datetime.utcnow()
        db.session.commit()

        if changes_log:
            log_action(
                'EDIT_ATTENDANCE',
                'ATTENDANCE',
                session_obj.id,
                None,
                f"Updated attendance for {session_obj.batch.batch_code} ({session_obj.session_date}): " + ", ".join(changes_log)
            )

        flash('Attendance session updated successfully!', 'success')
        return redirect(url_for('attendance.view_session', session_id=session_obj.id))

    return render_template('attendance/edit_session.html', session=session_obj, records=records)


# ==========================================
# 3.1 TOGGLE ATTENDANCE UNLOCK (HOD / ADMIN)
# ==========================================

@attendance_bp.route('/toggle-unlock', methods=['POST'])
@teacher_or_admin_required
def toggle_unlock():
    if not (current_user.is_admin or current_user.is_hod):
        flash('Unauthorized: Only Admin or HOD can unlock attendance sessions for teachers.', 'danger')
        abort(403)

    batch_id = request.form.get('batch_id', type=int)
    subject_id = request.form.get('subject_id', type=int)
    session_date_str = request.form.get('session_date', '').strip()
    action = request.form.get('action', 'unlock')

    if not batch_id or not subject_id or not session_date_str:
        flash('Missing parameters to unlock attendance.', 'warning')
        return redirect(request.referrer or url_for('attendance.mark'))

    try:
        session_date = datetime.strptime(session_date_str, '%Y-%m-%d').date()
    except ValueError:
        flash('Invalid session date.', 'danger')
        return redirect(request.referrer or url_for('attendance.mark'))

    from app.models import AttendanceUnlock
    existing = AttendanceUnlock.query.filter_by(
        batch_id=batch_id,
        subject_id=subject_id,
        session_date=session_date
    ).first()

    if action == 'unlock':
        if not existing:
            unlock_item = AttendanceUnlock(
                batch_id=batch_id,
                subject_id=subject_id,
                session_date=session_date,
                unlocked_by_id=current_user.id,
                is_active=True
            )
            db.session.add(unlock_item)
        else:
            existing.is_active = True
            existing.unlocked_by_id = current_user.id
        db.session.commit()
        log_action('UNLOCK_ATTENDANCE', 'ATTENDANCE', None, None, f"Unlocked attendance for Batch {batch_id}, Subject {subject_id} on {session_date_str}")
        flash('Attendance session unlocked successfully! The teacher can now mark or re-edit attendance.', 'success')
    else:
        if existing:
            existing.is_active = False
            db.session.commit()
            log_action('LOCK_ATTENDANCE', 'ATTENDANCE', None, None, f"Locked attendance for Batch {batch_id}, Subject {subject_id} on {session_date_str}")
            flash('Attendance session locked for the teacher.', 'info')

    return redirect(request.referrer or url_for('attendance.mark', batch_id=batch_id, subject_id=subject_id, session_date=session_date_str))


@attendance_bp.route('/bulk-unlock', methods=['POST'])
@teacher_or_admin_required
def bulk_unlock():
    """Allow Admin or HOD to unlock/lock 1 day or a multi-date range for a single subject or all subjects."""
    if not (current_user.is_admin or current_user.is_hod):
        flash('Unauthorized: Only Admin or HOD can manage teacher attendance unlock windows.', 'danger')
        abort(403)

    action = request.form.get('action', 'unlock').strip()

    if action == 'lock_all':
        locked_count = AttendanceUnlock.query.filter_by(is_active=True).update({'is_active': False})
        db.session.commit()
        log_action('LOCK_ALL_ATTENDANCE', 'ATTENDANCE', None, None, f"Locked {locked_count} active unlock slot(s)")
        flash(f'Locked all {locked_count} active unlock slot(s). Teachers now follow timetable schedule only.', 'info')
        return redirect(request.referrer or url_for('attendance.mark'))

    batch_id = request.form.get('batch_id', type=int)
    subject_val = request.form.get('subject_id', 'all').strip()
    start_date_str = request.form.get('start_date', '').strip()
    end_date_str = request.form.get('end_date', '').strip() or start_date_str
    reason = request.form.get('reason', '').strip() or None

    if not batch_id or not start_date_str:
        flash('Please select a Batch and From Date.', 'warning')
        return redirect(request.referrer or url_for('attendance.mark'))

    batch = Batch.query.get_or_404(batch_id)

    try:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
    except ValueError:
        flash('Invalid date format provided.', 'danger')
        return redirect(request.referrer or url_for('attendance.mark'))

    if start_date > end_date:
        flash('From Date cannot be later than To Date.', 'warning')
        return redirect(request.referrer or url_for('attendance.mark', batch_id=batch_id))

    num_days = (end_date - start_date).days + 1
    if num_days > 62:
        flash('Please select a date range of at most 62 days at a time.', 'warning')
        return redirect(request.referrer or url_for('attendance.mark', batch_id=batch_id))

    if subject_val == 'all':
        batch_subjs = BatchSubject.query.filter_by(batch_id=batch_id).all()
        target_subj_ids = [bs.subject_id for bs in batch_subjs if bs.subject and bs.subject.status == 'Active']
        if not target_subj_ids:
            target_subj_ids = [s.id for s in Subject.query.filter_by(status='Active').all()]
        subject_label = "All Subjects"
        redirect_subject_id = None
    else:
        try:
            subj_id_int = int(subject_val)
        except ValueError:
            flash('Invalid subject selection.', 'danger')
            return redirect(request.referrer or url_for('attendance.mark', batch_id=batch_id))
        subj = Subject.query.get_or_404(subj_id_int)
        target_subj_ids = [subj.id]
        subject_label = f"{subj.subject_code} ({subj.subject_name})"
        redirect_subject_id = subj.id

    if not target_subj_ids:
        flash('No active subjects found for this batch.', 'warning')
        return redirect(request.referrer or url_for('attendance.mark', batch_id=batch_id))

    existing_rows = AttendanceUnlock.query.filter(
        AttendanceUnlock.batch_id == batch_id,
        AttendanceUnlock.subject_id.in_(target_subj_ids),
        AttendanceUnlock.session_date >= start_date,
        AttendanceUnlock.session_date <= end_date
    ).all()
    existing_map = {(row.subject_id, row.session_date): row for row in existing_rows}

    affected = 0
    for day_offset in range(num_days):
        cur_date = start_date + timedelta(days=day_offset)
        for sid in target_subj_ids:
            row = existing_map.get((sid, cur_date))
            if action == 'unlock':
                if row:
                    row.is_active = True
                    row.unlocked_by_id = current_user.id
                    if reason:
                        row.reason = reason
                else:
                    db.session.add(AttendanceUnlock(
                        batch_id=batch_id,
                        subject_id=sid,
                        session_date=cur_date,
                        unlocked_by_id=current_user.id,
                        reason=reason,
                        is_active=True
                    ))
                affected += 1
            elif action == 'lock':
                if row and row.is_active:
                    row.is_active = False
                    affected += 1

    db.session.commit()

    date_label = (
        start_date.strftime('%d-%m-%Y')
        if start_date == end_date
        else f"{start_date.strftime('%d-%m-%Y')} to {end_date.strftime('%d-%m-%Y')} ({num_days} days)"
    )

    if action == 'unlock':
        log_action('BULK_UNLOCK_ATTENDANCE', 'ATTENDANCE', None, None, f"Unlocked {batch.batch_code} | {subject_label} | {date_label} | {affected} slots")
        flash(f'Unlocked {subject_label} in {batch.batch_code} for {date_label}! Teachers can now mark or edit their assigned subject attendance.', 'success')
    else:
        log_action('BULK_LOCK_ATTENDANCE', 'ATTENDANCE', None, None, f"Locked {batch.batch_code} | {subject_label} | {date_label} | {affected} slots")
        flash(f'Locked {subject_label} in {batch.batch_code} for {date_label} ({affected} slot(s) closed).', 'info')

    return redirect(url_for('attendance.mark', batch_id=batch_id, subject_id=redirect_subject_id, session_date=start_date_str))


# ==========================================
# 4. ATTENDANCE HISTORY
# ==========================================

@attendance_bp.route('/history')
@teacher_or_admin_required
def history():
    batch_filter = request.args.get('batch_id', type=int)
    subject_filter = request.args.get('subject_id', type=int)
    student_filter = request.args.get('student_id', type=int)
    status_filter = request.args.get('status', '').strip()
    start_date_str = request.args.get('start_date', '').strip()
    end_date_str = request.args.get('end_date', '').strip()
    page = request.args.get('page', 1, type=int)

    query = AttendanceRecord.query.join(AttendanceSession).join(Student).join(Batch, AttendanceSession.batch_id == Batch.id)

    if current_user.is_teacher and not (current_user.is_admin or current_user.is_hod):
        t_batch_ids = get_teacher_batch_ids(current_user)
        query = query.filter(AttendanceSession.batch_id.in_(t_batch_ids) if t_batch_ids else False)

    if batch_filter:
        query = query.filter(AttendanceSession.batch_id == batch_filter)
    if subject_filter:
        query = query.filter(AttendanceSession.subject_id == subject_filter)
    if student_filter:
        query = query.filter(AttendanceRecord.student_id == student_filter)
    if status_filter:
        query = query.filter(AttendanceRecord.status == status_filter)

    if start_date_str:
        try:
            sd = datetime.strptime(start_date_str, '%Y-%m-%d').date()
            query = query.filter(AttendanceSession.session_date >= sd)
        except ValueError:
            pass

    if end_date_str:
        try:
            ed = datetime.strptime(end_date_str, '%Y-%m-%d').date()
            query = query.filter(AttendanceSession.session_date <= ed)
        except ValueError:
            pass

    pagination = query.order_by(AttendanceSession.session_date.desc(), AttendanceRecord.id.desc()).paginate(page=page, per_page=20, error_out=False)

    batches = Batch.query.filter_by(status='Active').order_by(Batch.batch_name).all()
    if current_user.is_teacher and not (current_user.is_admin or current_user.is_hod):
        t_batch_ids = get_teacher_batch_ids(current_user)
        batches = [b for b in batches if b.id in t_batch_ids]

    subjects = Subject.query.filter_by(status='Active').order_by(Subject.subject_name).all()

    return render_template(
        'attendance/history.html',
        pagination=pagination,
        records=pagination.items,
        batches=batches,
        subjects=subjects,
        batch_filter=batch_filter,
        subject_filter=subject_filter,
        student_filter=student_filter,
        status_filter=status_filter,
        start_date_str=start_date_str,
        end_date_str=end_date_str
    )


# ==========================================
# 5. MONTHLY ATTENDANCE GRID VIEW
# ==========================================

@attendance_bp.route('/monthly')
@teacher_or_admin_required
def monthly():
    today = date.today()
    month = request.args.get('month', today.month, type=int)
    year = request.args.get('year', today.year, type=int)
    selected_batch_id = request.args.get('batch_id', type=int)
    selected_subject_id = request.args.get('subject_id', type=int)

    # Days in the selected month
    _, num_days = monthrange(year, month)
    days = list(range(1, num_days + 1))

    batches = Batch.query.filter_by(status='Active').order_by(Batch.batch_name).all()
    if current_user.is_teacher and not (current_user.is_admin or current_user.is_hod):
        t_batch_ids = get_teacher_batch_ids(current_user)
        batches = [b for b in batches if b.id in t_batch_ids]

    subjects = Subject.query.filter_by(status='Active').order_by(Subject.subject_name).all()

    selected_batch = None
    matrix = []

    if selected_batch_id:
        selected_batch = Batch.query.get_or_404(selected_batch_id)
        if not check_batch_access(selected_batch, current_user):
            flash('Access denied for this batch.', 'danger')
            abort(403)

        students = selected_batch.get_enrolled_students()

        # Fetch sessions for this batch, month, year
        start_date = date(year, month, 1)
        end_date = date(year, month, num_days)

        sess_query = AttendanceSession.query.filter(
            AttendanceSession.batch_id == selected_batch_id,
            AttendanceSession.session_date >= start_date,
            AttendanceSession.session_date <= end_date
        )
        if selected_subject_id:
            sess_query = sess_query.filter(AttendanceSession.subject_id == selected_subject_id)

        sessions = sess_query.all()
        session_map = {}  # date -> session_id
        for s in sessions:
            session_map[s.session_date.day] = s.id

        session_ids = [s.id for s in sessions]
        all_records = AttendanceRecord.query.filter(AttendanceRecord.session_id.in_(session_ids)).all() if session_ids else []

        # Map: (student_id, session_id) -> status
        rec_map = {(r.student_id, r.session_id): r.status for r in all_records}

        for st in students:
            row_statuses = []
            present_count = 0
            total_classes = 0

            for d in days:
                sess_id = session_map.get(d)
                if sess_id:
                    st_status = rec_map.get((st.id, sess_id), '-')
                    row_statuses.append(st_status)
                    if st_status != '-':
                        total_classes += 1
                        if st_status == 'Present':
                            present_count += 1
                else:
                    row_statuses.append('-')

            pct = round((present_count / total_classes) * 100.0, 1) if total_classes > 0 else 0.0
            matrix.append({
                'student': st,
                'days': row_statuses,
                'total_classes': total_classes,
                'present_count': present_count,
                'percentage': pct
            })

    months_list = [
        (1, 'January'), (2, 'February'), (3, 'March'), (4, 'April'),
        (5, 'May'), (6, 'June'), (7, 'July'), (8, 'August'),
        (9, 'September'), (10, 'October'), (11, 'November'), (12, 'December')
    ]

    return render_template(
        'attendance/monthly.html',
        batches=batches,
        subjects=subjects,
        selected_batch=selected_batch,
        selected_batch_id=selected_batch_id,
        selected_subject_id=selected_subject_id,
        month=month,
        year=year,
        days=days,
        matrix=matrix,
        months_list=months_list
    )


# ==========================================
# 6. ASYNC API FOR CLIENT CHECKS
# ==========================================

@attendance_bp.route('/api/check-session')
@teacher_or_admin_required
def api_check_session():
    """Returns JSON check whether session exists for batch+subject+date."""
    batch_id = request.args.get('batch_id', type=int)
    subject_id = request.args.get('subject_id', type=int)
    date_str = request.args.get('session_date', '').strip()

    if not (batch_id and subject_id and date_str):
        return jsonify({'exists': False}), 200

    try:
        s_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'exists': False, 'error': 'Invalid date'}), 400

    session_obj = AttendanceSession.query.filter_by(
        batch_id=batch_id,
        subject_id=subject_id,
        session_date=s_date
    ).first()

    if session_obj:
        return jsonify({
            'exists': True,
            'session_id': session_obj.id,
            'marked_by': session_obj.marked_by.full_name,
            'total_students': session_obj.total_records,
            'present': session_obj.present_count,
            'absent': session_obj.absent_count,
            'leave': session_obj.leave_count
        })

    return jsonify({'exists': False})

