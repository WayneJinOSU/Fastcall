import { fireEvent, render, screen } from '@testing-library/react';
import Select from './Select';

const options = [{ value: 'CNY', label: 'CNY' }, { value: 'EUR', label: 'EUR' }];

describe('Select', () => {
  it('closes and prevents changes when it becomes disabled', () => {
    const onChange = vi.fn();
    const { rerender } = render(<Select ariaLabel="账单币种" value="CNY" options={options} onChange={onChange} />);
    fireEvent.click(screen.getByRole('button', { name: '账单币种' }));
    expect(screen.getByRole('listbox')).toBeInTheDocument();
    rerender(<Select ariaLabel="账单币种" value="CNY" options={options} onChange={onChange} disabled />);
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalled();
  });

  it('does not open while disabled', () => {
    render(<Select ariaLabel="账单币种" value="CNY" options={options} onChange={vi.fn()} disabled />);
    fireEvent.click(screen.getByRole('button', { name: '账单币种' }));
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
  });
});
