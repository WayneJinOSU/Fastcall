import { fireEvent, render, screen } from '@testing-library/react';
import DateTimePicker from './DateTimePicker';

const props = {
  value: '2026-12-19T02:00:00Z',
  ariaLabel: '生效时间',
};

describe('DateTimePicker', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-19T02:00:00Z'));
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('applies a future date and time once', () => {
    const onChange = vi.fn();
    render(<DateTimePicker {...props} onChange={onChange} />);
    fireEvent.click(screen.getByRole('button', { name: '生效时间' }));
    expect(screen.getByRole('dialog', { name: '生效时间选择' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '下个月' }));
    fireEvent.click(screen.getByRole('button', { name: '2027-01-05' }));
    fireEvent.change(screen.getByLabelText('时间'), { target: { value: '18:30' } });
    fireEvent.click(screen.getByRole('button', { name: '应用' }));
    expect(onChange).toHaveBeenCalledOnce();
    expect(onChange).toHaveBeenCalledWith('2027-01-05T10:30:00.000Z');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('does not submit changes cancelled by button, Escape or backdrop', () => {
    const onChange = vi.fn();
    render(<DateTimePicker {...props} onChange={onChange} />);
    fireEvent.click(screen.getByRole('button', { name: '生效时间' }));
    fireEvent.click(screen.getByRole('button', { name: '2026-12-25' }));
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    fireEvent.click(screen.getByRole('button', { name: '生效时间' }));
    fireEvent.click(screen.getByRole('button', { name: '2026-12-25' }));
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: '生效时间' }));
    fireEvent.click(screen.getByRole('button', { name: '2026-12-25' }));
    fireEvent.click(document.querySelector('.calendar-backdrop')!);
    fireEvent.click(screen.getByRole('button', { name: '生效时间' }));
    expect(screen.getByLabelText('日期')).toHaveValue('2026-12-19');
    expect(screen.getByLabelText('时间')).toHaveValue('10:00');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('uses the shared month navigation and restores it with shortcuts', () => {
    render(<DateTimePicker {...props} onChange={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '生效时间' }));
    fireEvent.click(screen.getByRole('button', { name: '下个月' }));
    expect(screen.getByText('2027 年 1 月')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '2027-01-05' }));
    expect(screen.getByLabelText('日期')).toHaveValue('2027-01-05');
    fireEvent.click(screen.getByRole('button', { name: '现在' }));
    expect(screen.getByLabelText('日期')).toHaveValue('2026-12-19');
    expect(screen.getByText('2026 年 12 月')).toBeInTheDocument();
  });
});
