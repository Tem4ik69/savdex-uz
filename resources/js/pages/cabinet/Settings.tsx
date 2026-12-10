import { useForm, usePage } from '@inertiajs/react';
import { Link } from '@/components/ui/Link';
import { Send, ShieldCheck } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Panel } from '@/components/cabinet';
import { CompanyInfoPanel } from '@/components/cabinet/CompanyInfoPanel';
import { CabinetLayout } from '@/layouts/CabinetLayout';
import { routes } from '@/routes';
import { SelectField } from '@/components/SelectField';
import { cn } from '@/lib/cn';
import { t } from '@/lib/i18n';
import type { SharedProps } from '@/types';

interface Notification {
    event: string;
    label: string;
    email: boolean;
    telegram: boolean;
}

interface Props {
    profile: {
        name: string;
        email: string;
        phone: string | null;
        locale: string;
        email_verified: boolean;
        phone_verified: boolean;
    };
    /** Код по SMS: настроен ли и на какой номер уже ушёл */
    sms?: { available: boolean; sentTo: string | null };
    notifications: Notification[];
    telegram: { available: boolean; linked: boolean; username: string | null };
    security: { two_factor: boolean; last_login_at: string | null; last_login_ip: string | null };
    is_owner: boolean;
    /** Категории компании: по ним бот присылает новинки; null — компании ещё нет */
    categories: {
        options: { id: number; name: string }[];
        selected: number[];
        max: number;
        editable: boolean;
    } | null;
    /** Новые объявления и тендеры в Telegram не на паузе */
    feed: boolean;
}

// Языки названы на самих себе — переводить их нельзя
const LOCALES = [
    ['ru', 'Русский'],
    ['uz', 'O‘zbekcha'],
    ['en', 'English'],
    ['zh', '中文'],
    ['tr', 'Türkçe'],
];

/** Текущий пароль — перед сменой телефона и Telegram: ими возвращают доступ */
function CurrentPassword({
    id,
    value,
    error,
    onChange,
}: {
    id: string;
    value: string;
    error?: string;
    onChange: (value: string) => void;
}) {
    return (
        <div className="field">
            <label className="label" htmlFor={id}>
                {t('cabinet.settings.current_password')}
            </label>
            <input
                id={id}
                className="input"
                type="password"
                autoComplete="current-password"
                value={value}
                onChange={(e) => onChange(e.target.value)}
            />
            {error ? (
                <p className="hint" style={{ color: 'var(--danger)' }}>{error}</p>
            ) : (
                <p className="hint">{t('cabinet.settings.password_hint')}</p>
            )}
        </div>
    );
}

export default function Settings({
    profile,
    sms,
    notifications,
    telegram,
    security,
    is_owner,
    categories,
    feed,
}: Props) {
    // У физлица и фрилансера всё о себе — в «Моём профиле» и меняется там
    // когда угодно: второй блок «Данные компании» с полями организации им не нужен
    const person = Boolean(usePage<SharedProps>().props.auth?.company?.person);
    const [rows, setRows] = useState(notifications);
    const [chosen, setChosen] = useState(categories?.selected ?? []);
    const [feedOn, setFeedOn] = useState(feed);
    const [confirmDelete, setConfirmDelete] = useState(false);

    const notify = useForm<{ notifications: Notification[] }>({ notifications });
    const link = useForm({ current_password: '' });
    const unlink = useForm({ current_password: '' });
    const form = useForm({
        name: profile.name,
        phone: profile.phone ?? '',
        locale: profile.locale,
        current_password: '',
    });
    const phoneChanged = form.data.phone.trim() !== (profile.phone ?? '');
    const remove = useForm({ password: '' });
    const [changing, setChanging] = useState(false);
    const passwordForm = useForm({ current_password: '', password: '', password_confirmation: '' });
    const smsSend = useForm({});
    const smsCheck = useForm({ sms_code: '', current_password: '' });
    const pick = useForm<{ categories: number[] }>({ categories: chosen });
    const feedForm = useForm<{ on: boolean }>({ on: feed });

    // Кнопки бота ведут на #categories и #telegram: страница рисуется
    // в браузере, и сам браузер до блока не докручивает
    useEffect(() => {
        const hash = window.location.hash;

        if (hash === '#categories' || hash === '#telegram') {
            document.getElementById(hash.slice(1))?.scrollIntoView({ block: 'start' });
        }
    }, []);

    function toggleCategory(id: number) {
        if (!categories?.editable) return;

        const next = chosen.includes(id) ? chosen.filter((c) => c !== id) : [...chosen, id];

        if (next.length > categories.max) return;

        setChosen(next);
        pick.transform(() => ({ categories: next }));
        pick.patch(routes.cabinetSettings + '/categories', {
            preserveScroll: true,
            // Сервер не принял — вернуть, как было
            onError: () => setChosen(chosen),
        });
    }

    function toggleFeed() {
        const next = !feedOn;
        setFeedOn(next);
        feedForm.transform(() => ({ on: next }));
        feedForm.patch(routes.cabinetSettings + '/telegram-feed', { preserveScroll: true });
    }

    function toggle(event: string, channel: 'email' | 'telegram') {
        const next = rows.map((r) => (r.event === event ? { ...r, [channel]: !r[channel] } : r));
        setRows(next);

        // transform, а не setData: setData обновляет состояние асинхронно,
        // и запрос ушёл бы с прежними значениями
        notify.transform(() => ({ notifications: next }));
        notify.patch(routes.cabinetSettings + '/notifications', { preserveScroll: true });
    }

    return (
        <CabinetLayout title={t('cabinet.settings.title')} heading={t('cabinet.settings.title')}>
            <div className="grid grid-2">
                <div className="stack-16">
                    <Panel title={t('cabinet.settings.notifications')}>
                        <div className="table-wrap" style={{ border: 'none' }}>
                            <table className="table" style={{ minWidth: 0 }}>
                                <thead>
                                    <tr>
                                        <th>{t('cabinet.settings.event')}</th>
                                        <th className="center">{t('cabinet.settings.email')}</th>
                                        {/* Бот не настроен — столбец обещал бы то, чего нет */}
                                        {telegram.available && <th className="center">Telegram</th>}
                                    </tr>
                                </thead>
                                <tbody>
                                    {rows.map((r) => (
                                        <tr key={r.event}>
                                            <td>{r.label}</td>
                                            <td className="center">
                                                <input
                                                    type="checkbox"
                                                    aria-label={t('cabinet.settings.email_aria', { label: r.label })}
                                                    checked={r.email}
                                                    onChange={() => toggle(r.event, 'email')}
                                                />
                                            </td>
                                            {telegram.available && (
                                                <td className="center">
                                                    {/* Пока Telegram не привязан, отмечать нечего — ниже кнопка привязки */}
                                                    <input
                                                        type="checkbox"
                                                        aria-label={`${r.label} — Telegram`}
                                                        checked={r.telegram && telegram.linked}
                                                        disabled={!telegram.linked}
                                                        onChange={() => toggle(r.event, 'telegram')}
                                                    />
                                                </td>
                                            )}
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                        <p className="t-sm muted mt-16">{t('cabinet.settings.saved_instantly')}</p>
                    </Panel>

                    {/* Сюда ведёт кнопка «Изменить категории» из бота */}
                    {categories && (
                        <div id="categories">
                            <Panel title={t('cabinet.settings.categories_title')}>
                                <p className="t-sm muted" style={{ marginBottom: 12 }}>
                                    {t('cabinet.settings.categories_lead')}
                                </p>
                                <div className="row wrap" style={{ gap: 6 }}>
                                    {categories.options.map((c) => {
                                        const active = chosen.includes(c.id);
                                        const full = !active && chosen.length >= categories.max;

                                        return (
                                            <button
                                                key={c.id}
                                                type="button"
                                                className={cn('chip', active && 'chip-active')}
                                                aria-pressed={active}
                                                disabled={!categories.editable || full || pick.processing}
                                                onClick={() => toggleCategory(c.id)}
                                            >
                                                {c.name}
                                            </button>
                                        );
                                    })}
                                </div>
                                {pick.errors.categories && (
                                    <p className="hint" style={{ color: 'var(--danger)' }}>{pick.errors.categories}</p>
                                )}
                                <p className="t-sm muted mt-16">
                                    {chosen.length === 0
                                        ? t('cabinet.settings.categories_empty')
                                        : categories.editable
                                          ? t('cabinet.settings.categories_hint', { max: categories.max })
                                          : t('cabinet.settings.categories_owner_note')}
                                </p>
                            </Panel>
                        </div>
                    )}

                    {/* Данные компании меняет только владелец: сотрудник
                        видит их на странице «Компания» */}
                    {is_owner && !person && <CompanyInfoPanel />}
                </div>

                <div className="stack-16">
                    <Panel title={t('cabinet.settings.profile')}>
                        <div className="field">
                            <label className="label" htmlFor="s-name">
                                {t('cabinet.settings.name')}
                            </label>
                            <input
                                id="s-name"
                                className="input"
                                value={form.data.name}
                                onChange={(e) => form.setData('name', e.target.value)}
                            />
                            {form.errors.name && <p className="hint" style={{ color: 'var(--danger)' }}>{form.errors.name}</p>}
                        </div>

                        <div className="field">
                            <label className="label" htmlFor="s-phone">
                                {t('cabinet.settings.phone')}
                            </label>
                            <input
                                id="s-phone"
                                className="input"
                                value={form.data.phone}
                                onChange={(e) => form.setData('phone', e.target.value)}
                            />
                            {form.errors.phone ? (
                                <p className="hint" style={{ color: 'var(--danger)' }}>{form.errors.phone}</p>
                            ) : (
                                <p className="hint">
                                    {profile.phone_verified ? t('cabinet.settings.phone_verified') : t('cabinet.settings.phone_unverified')}{t('cabinet.settings.phone_note')}
                                </p>
                            )}
                            {(smsSend.errors as Record<string, string | undefined>).phone && (
                                <p className="hint" style={{ color: 'var(--danger)' }}>
                                    {(smsSend.errors as Record<string, string | undefined>).phone}
                                </p>
                            )}
                            {/* Подтверждение номера кодом из SMS: сохранённый номер, не вписанный сейчас */}
                            {!profile.phone_verified && sms?.available && form.data.phone === (profile.phone ?? '') && (
                                <div className="stack-8 mt-8">
                                    <button
                                        type="button"
                                        className="btn btn-secondary btn-sm"
                                        disabled={smsSend.processing || !profile.phone}
                                        onClick={() =>
                                            smsSend.post(routes.cabinetSettings + '/phone/send', { preserveScroll: true })
                                        }
                                    >
                                        {sms.sentTo ? t('cabinet.settings.phone_sms_resend') : t('cabinet.settings.phone_sms_send')}
                                    </button>
                                    {sms.sentTo && (
                                        <>
                                            <CurrentPassword
                                                id="s-sms-password"
                                                value={smsCheck.data.current_password}
                                                error={smsCheck.errors.current_password}
                                                onChange={(value) => smsCheck.setData('current_password', value)}
                                            />
                                            <div className="row" style={{ gap: 8 }}>
                                                <input
                                                    className="input"
                                                    inputMode="numeric"
                                                    autoComplete="one-time-code"
                                                    maxLength={10}
                                                    aria-label={t('auth.reg_sms_code_label', { phone: sms.sentTo })}
                                                    placeholder={t('auth.reg_sms_code_label', { phone: sms.sentTo })}
                                                    value={smsCheck.data.sms_code}
                                                    onChange={(e) => {
                                                        smsCheck.setData('sms_code', e.target.value.replace(/\D/g, ''));
                                                        if (smsCheck.errors.sms_code) smsCheck.clearErrors('sms_code');
                                                    }}
                                                />
                                                <button
                                                    type="button"
                                                    className="btn btn-primary btn-sm"
                                                    disabled={
                                                        smsCheck.processing ||
                                                        smsCheck.data.sms_code.length < 4 ||
                                                        smsCheck.data.current_password === ''
                                                    }
                                                    onClick={() =>
                                                        smsCheck.post(routes.cabinetSettings + '/phone/confirm', {
                                                            preserveScroll: true,
                                                            onSuccess: () => smsCheck.reset(),
                                                        })
                                                    }
                                                >
                                                    {t('cabinet.settings.phone_sms_confirm')}
                                                </button>
                                            </div>
                                        </>
                                    )}
                                    {smsCheck.errors.sms_code && (
                                        <p className="hint" style={{ color: 'var(--danger)' }}>{smsCheck.errors.sms_code}</p>
                                    )}
                                </div>
                            )}
                        </div>

                        {phoneChanged && (
                            <CurrentPassword
                                id="s-phone-password"
                                value={form.data.current_password}
                                error={form.errors.current_password}
                                onChange={(value) => form.setData('current_password', value)}
                            />
                        )}

                        <div className="field">
                            <label className="label" htmlFor="s-locale">
                                {t('cabinet.settings.language')}
                            </label>
                            <SelectField
                                id="s-locale"
                                ariaLabel={t('cabinet.settings.language')}
                                value={form.data.locale}
                                onChange={(value) => form.setData('locale', value)}
                                options={LOCALES.map(([code, label]) => ({ value: code, label }))}
                            />
                        </div>

                        <div className="field">
                            <label className="label">{t('cabinet.settings.email')}</label>
                            <p className="t-sm">
                                {profile.email}{' '}
                                {profile.email_verified ? (
                                    <span className="badge badge-verified">{t('cabinet.settings.email_verified')}</span>
                                ) : (
                                    <Link href={routes.verifyNotice} className="badge badge-warning">
                                        {t('cabinet.settings.email_verify')}
                                    </Link>
                                )}
                            </p>
                        </div>

                        <button
                            className="btn btn-primary mt-16"
                            disabled={form.processing}
                            onClick={() =>
                                form.patch(routes.cabinetSettings + '/profile', {
                                    preserveScroll: true,
                                    onSuccess: () => form.setData('current_password', ''),
                                })
                            }
                        >
                            {t('cabinet.settings.save')}
                        </button>
                    </Panel>

                    {/* Telegram — не украшение: это второй способ вернуть
                        доступ, когда рабочая почта потеряна вместе
                        с сотрудником, который её заводил */}
                    {telegram.available && (
                        <div id="telegram">
                            <Panel title={t('cabinet.settings.telegram_title')}>
                                <p className="t-sm muted" style={{ marginBottom: 16 }}>
                                    {t('cabinet.settings.telegram_lead')}
                                </p>

                                {telegram.linked && (
                                    <label className="row" style={{ gap: 8, marginBottom: 16 }}>
                                        <input
                                            type="checkbox"
                                            checked={feedOn}
                                            disabled={feedForm.processing}
                                            onChange={toggleFeed}
                                        />
                                        <span>{t('cabinet.settings.feed_label')}</span>
                                    </label>
                                )}

                                {telegram.linked ? (
                                    <>
                                        <CurrentPassword
                                            id="s-telegram-password"
                                            value={unlink.data.current_password}
                                            error={unlink.errors.current_password}
                                            onChange={(value) => unlink.setData('current_password', value)}
                                        />
                                        <div className="row-between" style={{ gap: 12 }}>
                                            <span>
                                                <span className="badge badge-supply">{t('cabinet.settings.telegram_linked')}</span>
                                                {telegram.username && <b className="ml-8">@{telegram.username}</b>}
                                            </span>
                                            <button
                                                type="button"
                                                className="btn btn-secondary"
                                                disabled={unlink.processing || unlink.data.current_password === ''}
                                                onClick={() =>
                                                    unlink.delete(routes.cabinetSettings + '/telegram', {
                                                        preserveScroll: true,
                                                        onSuccess: () => unlink.reset(),
                                                    })
                                                }
                                            >
                                                {t('cabinet.settings.telegram_disconnect')}
                                            </button>
                                        </div>
                                    </>
                                ) : (
                                    <>
                                        <CurrentPassword
                                            id="s-telegram-password"
                                            value={link.data.current_password}
                                            error={link.errors.current_password}
                                            onChange={(value) => link.setData('current_password', value)}
                                        />
                                        {/* Не ссылка на бот, а запрос к серверу:
                                            одноразовый токен привязки выдаётся
                                            в момент нажатия и живёт 15 минут */}
                                        <button
                                            type="button"
                                            className="btn btn-secondary btn-block"
                                            onClick={() => link.post(routes.cabinetSettings + '/telegram')}
                                            disabled={link.processing || link.data.current_password === ''}
                                        >
                                            <Send aria-hidden className="size-4" />{' '}
                                            {t('cabinet.settings.telegram_connect')}
                                        </button>
                                        <p className="t-sm muted mt-8">{t('cabinet.settings.telegram_hint')}</p>
                                    </>
                                )}
                            </Panel>
                        </div>
                    )}

                    <Panel title={t('cabinet.settings.security')}>
                        <div className="row-between" style={{ marginBottom: 16, gap: 12 }}>
                            <div>
                                <b>{t('cabinet.settings.two_factor')}</b>
                                <p className="t-sm muted">{t('cabinet.settings.two_factor_text')}</p>
                            </div>
                            {/* Отключённая кнопка без объяснения читается как
                                поломка. Пока двухфакторной нет — говорим об этом */}
                            <span className="badge badge-neutral">{t('cabinet.settings.soon')}</span>
                        </div>

                        {security.last_login_at && (
                            <p className="t-sm muted" style={{ marginBottom: 16 }}>
                                {t('cabinet.settings.last_login', { date: security.last_login_at })}
                                {security.last_login_ip && ` ${t('cabinet.settings.last_login_ip', { ip: security.last_login_ip })}`}
                            </p>
                        )}

                        {/* Смена пароля здесь же: текущий, новый, повтор. Раньше
                            кнопка вела на «Забыли пароль», а оттуда вошедшего
                            отправляло на главную */}
                        {changing ? (
                            <form
                                onSubmit={(e) => {
                                    e.preventDefault();
                                    passwordForm.post(routes.cabinetSettings + '/password', {
                                        preserveScroll: true,
                                        onSuccess: () => {
                                            passwordForm.reset();
                                            setChanging(false);
                                        },
                                    });
                                }}
                                noValidate
                            >
                                {(
                                    [
                                        ['current_password', 'cabinet.settings.current_password', 'current-password'],
                                        ['password', 'auth.new_password_label', 'new-password'],
                                        ['password_confirmation', 'auth.password_confirm_label', 'new-password'],
                                    ] as const
                                ).map(([key, label, autoComplete], i) => (
                                    <div className="field" key={key}>
                                        <label className="label" htmlFor={`s-${key}`}>
                                            {t(label)}
                                        </label>
                                        <input
                                            id={`s-${key}`}
                                            className="input"
                                            type="password"
                                            autoComplete={autoComplete}
                                            autoFocus={i === 0}
                                            value={passwordForm.data[key]}
                                            onChange={(e) => passwordForm.setData(key, e.target.value)}
                                        />
                                        {passwordForm.errors[key] && (
                                            <p className="hint" style={{ color: 'var(--danger)' }}>
                                                {passwordForm.errors[key]}
                                            </p>
                                        )}
                                    </div>
                                ))}
                                <div className="row" style={{ gap: 10 }}>
                                    <button type="submit" className="btn btn-primary btn-sm" disabled={passwordForm.processing}>
                                        {t('common.save')}
                                    </button>
                                    <button
                                        type="button"
                                        className="btn btn-ghost btn-sm"
                                        onClick={() => {
                                            passwordForm.reset();
                                            passwordForm.clearErrors();
                                            setChanging(false);
                                        }}
                                    >
                                        {t('common.cancel')}
                                    </button>
                                </div>
                            </form>
                        ) : (
                            <button type="button" className="btn btn-secondary btn-block" onClick={() => setChanging(true)}>
                                <ShieldCheck aria-hidden className="size-4" /> {t('cabinet.settings.change_password')}
                            </button>
                        )}
                    </Panel>

                    {/* Удаление владельца снимает объявления всей компании,
                        поэтому предупреждение конкретное, а не «данные будут удалены» */}
                    <div className="card" style={{ borderColor: 'rgba(220,38,38,.3)' }}>
                        <h2 className="t-h3" style={{ marginBottom: 8, color: 'var(--danger)' }}>
                            {t('cabinet.settings.delete_title')}
                        </h2>
                        <p className="t-sm muted" style={{ marginBottom: 16 }}>
                            {is_owner
                                ? t('cabinet.settings.delete_owner')
                                : t('cabinet.settings.delete_member')}
                        </p>

                        {confirmDelete ? (
                            <>
                                <div className="field">
                                    <label className="label" htmlFor="s-pass">
                            {t('cabinet.settings.delete_password')}
                                    </label>
                                    <input
                                        id="s-pass"
                                        className="input"
                                        type="password"
                                        autoFocus
                                        value={remove.data.password}
                                        onChange={(e) => remove.setData('password', e.target.value)}
                                    />
                                    {remove.errors.password && (
                                        <p className="hint" style={{ color: 'var(--danger)' }}>{remove.errors.password}</p>
                                    )}
                                </div>
                                <div className="row" style={{ gap: 10 }}>
                                    <button
                                        className="btn btn-danger btn-sm"
                                        disabled={remove.processing}
                                        onClick={() => remove.post(routes.cabinetSettings + '/delete')}
                                    >
                                        {t('cabinet.settings.delete_forever')}
                                    </button>
                                    <button className="btn btn-ghost btn-sm" onClick={() => setConfirmDelete(false)}>
                                        {t('common.cancel')}
                                    </button>
                                </div>
                            </>
                        ) : (
                            <button className="btn btn-danger btn-sm" onClick={() => setConfirmDelete(true)}>
                                {t('cabinet.settings.delete_account')}
                            </button>
                        )}
                    </div>
                </div>
            </div>
        </CabinetLayout>
    );
}
