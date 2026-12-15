from datetime import datetime
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import current_user

from app.models import (
    db, Batch, Student, Subject, User, Role,
    LeaveRequest, SubstituteSession, SubstituteRecord
)
from app.routes.attendance import get_ist_now
from app.utils.decorators import hod_or_admin_required
from app.utils.audit import log_action

substitute_bp = Blueprint('substitute', __name__)

PERIOD_SLOTS = [
    "Period 1 (09:00 - 10:00 AM)",
    "Period 2 (10:00 - 11:00 AM)",
    "Period 3 (11:20 - 12:20 PM)",
    "Period 4 (12:20 - 01:20 PM)",
    "Period 5 (02:00 - 03:00 PM)",
    "Extra / Substitute Slot",
]


@substitute_bp.route('/')
@hod_or_admin_required
def index():
    """List all substitute/proxy lecture sessions (excluded from student attendance %)."""
    batch_filter = request.args.get('batch_id', type=int)
    start_date_str = request.args.get('start_date', '').strip()
    end_date_str = request.args.get('end_date', '').strip()
    page = request.args.get('page', 1, type=int)

    query = SubstituteSession.query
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

    batches = Batch.query.filter_by(status='Active').order_by(Batch.batch_name).all()

    return render_template(
        'substitute/index.html',
        pagination=pagination,
        sessions=pagination.items,
        batches=batches,
        batch_filter=batch_filter,
        start_date_str=start_date_str,
        end_date_str=end_date_str
    )


@substitute_bp.route('/mark', methods=['GET', 'POST'])
@hod_or_admin_required
def mark():
    """Allow HOD or Admin to record a substitute lecture's attendance (excluded from student %)."""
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
        absent_teacher_id = request.form.get('absent_teacher_id', type=int) or None
        substitute_teacher_id = request.form.get('substitute_teacher_id', type=int) or None
        topic_notes = request.form.get('topic_notes', '').strip() or request.form.get('session_remarks', '').strip() or None

        sub_sess = SubstituteSession(
            batch_id=selected_batch.id,
            subject_id=subject_id,
            session_date=session_date,
            period_slot=period_slot,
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
@hod_or_admin_required
def view(sub_id):
    """View details of a substitute/proxy lecture session."""
    sub_sess = SubstituteSession.query.get_or_404(sub_id)
    records = (
        SubstituteRecord.query.filter_by(substitute_session_id=sub_sess.id)
        .join(Student)
        .order_by(Student.roll_number)
        .all()
    )
    return render_template('substitute/view.html', sub_session=sub_sess, records=records)


@substitute_bp.route('/<int:sub_id>/edit', methods=['GET', 'POST'])
@hod_or_admin_required
def edit(sub_id):
    """Allow HOD or Admin to edit a substitute lecture session and its attendance records."""
    sub_sess = SubstituteSession.query.get_or_404(sub_id)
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
        sub_sess.subject_id = request.form.get('subject_id', type=int) or None
        sub_sess.period_slot = request.form.get('period_slot', '').strip() or None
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
