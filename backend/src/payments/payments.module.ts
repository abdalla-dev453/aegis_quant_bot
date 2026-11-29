import {
  BadRequestException,
  Body,
  Controller,
  ForbiddenException,
  Get,
  Headers,
  Injectable,
  Module,
  NotFoundException,
  Param,
  ParseUUIDPipe,
  Post,
  Query,
  ServiceUnavailableException,
  UseGuards,
} from "@nestjs/common";
import {
  IsInt,
  IsNumber,
  IsOptional,
  IsString,
  Matches,
  Max,
  MaxLength,
  Min,
} from "class-validator";
import { createHmac, timingSafeEqual } from "node:crypto";
import { PrismaService } from "../prisma.service";
import { AuthGuard, Me, Roles } from "../common/auth";
import { cents, money } from "../common/money";
import { KENYAN_MOBILE_PATTERN, normalizeKenyanPhone } from "../common/phone";

class MpesaCallbackDto {
  @IsString() checkoutRequestId: string;
  @IsInt() resultCode: number;
  @IsOptional() @IsString() receiptNumber?: string;
}

class StkPushDto {
  @IsString()
  @Matches(KENYAN_MOBILE_PATTERN, { message: "Enter a valid Kenyan mobile number" })
  phone: string;
}

class ManualMpesaDto {
  @IsString() @MaxLength(32) @Matches(/^[A-Za-z0-9]{6,32}$/) receiptNumber: string;
  @IsNumber({ maxDecimalPlaces: 2 }) @Min(0.01) @Max(1_000_000_000) amount: number;
}

type CallbackResult = {
  checkoutRequestId: string;
  resultCode: number;
  receiptNumber?: string;
};

@Injectable()
class MpesaService {
  private cachedAccessToken?: string;
  private accessTokenExpiresAt = 0;

  constructor(private db: PrismaService) {}

  private signature(payload: CallbackResult) {
    const secret = process.env.MPESA_CALLBACK_SECRET;
    if (!secret) throw new ForbiddenException("M-Pesa callback is not configured");
    return createHmac("sha256", secret)
      .update(`${payload.checkoutRequestId}.${payload.resultCode}.${payload.receiptNumber ?? ""}`)
      .digest("hex");
  }

  private callbackToken() {
    const secret = process.env.MPESA_CALLBACK_SECRET;
    if (!secret) throw new ServiceUnavailableException("M-Pesa callback is not configured");
    return createHmac("sha256", secret).update("daraja-callback-url").digest("hex");
  }

  config() {
    const mode = process.env.MPESA_MODE ?? "mock";
    return {
      mode,
      mockEnabled: mode === "mock",
      stkEnabled: mode === "daraja" && this.hasDarajaConfig(),
    };
  }

  private hasDarajaConfig() {
    return [
      "MPESA_CONSUMER_KEY",
      "MPESA_CONSUMER_SECRET",
      "MPESA_SHORTCODE",
      "MPESA_PASSKEY",
      "MPESA_CALLBACK_URL",
      "MPESA_CALLBACK_SECRET",
    ].every((name) => Boolean(process.env[name]?.trim()));
  }

  async callback(payload: MpesaCallbackDto, signature?: string) {
    if (process.env.MPESA_MODE === "disabled") {
      throw new ForbiddenException("M-Pesa callback is disabled");
    }
    if (!signature || !/^[a-f0-9]{64}$/i.test(signature)) {
      throw new ForbiddenException("Invalid M-Pesa callback signature");
    }
    const expected = Buffer.from(this.signature(payload), "hex");
    const actual = Buffer.from(signature, "hex");
    if (actual.length !== expected.length || !timingSafeEqual(actual, expected)) {
      throw new ForbiddenException("Invalid M-Pesa callback signature");
    }
    return this.applyCallback(payload);
  }

  async darajaCallback(body: unknown, token?: string) {
    if (process.env.MPESA_MODE !== "daraja") {
      throw new ForbiddenException("Daraja callbacks are disabled");
    }
    const expected = Buffer.from(this.callbackToken());
    const actual = Buffer.from(token ?? "");
    if (actual.length !== expected.length || !timingSafeEqual(actual, expected)) {
      throw new ForbiddenException("Invalid M-Pesa callback token");
    }

    const callback = (body as any)?.Body?.stkCallback;
    const checkoutRequestId = callback?.CheckoutRequestID;
    const resultCode = callback?.ResultCode;
    if (
      typeof checkoutRequestId !== "string" ||
      !checkoutRequestId ||
      !Number.isInteger(Number(resultCode))
    ) {
      throw new BadRequestException("Invalid Daraja callback payload");
    }

    const values = callback?.CallbackMetadata?.Item;
    const metadata = Array.isArray(values)
      ? Object.fromEntries(
          values
            .filter((item: any) => typeof item?.Name === "string")
            .map((item: any) => [item.Name, item.Value]),
        )
      : {};
    const amount =
      typeof metadata.Amount === "number" ? metadata.Amount : Number.NaN;
    const receiptNumber =
      typeof metadata.MpesaReceiptNumber === "string"
        ? metadata.MpesaReceiptNumber
        : undefined;

    return this.applyCallback(
      {
        checkoutRequestId,
        resultCode: Number(resultCode),
        receiptNumber,
      },
      Number.isFinite(amount)
        ? cents(amount)
        : Number(resultCode) === 0
          ? -1
          : undefined,
    );
  }

  private async applyCallback(
    payload: CallbackResult,
    receivedAmountCents?: number,
  ) {
    return this.db.$transaction(async (tx) => {
      let payment = await tx.payment.findUnique({
        where: { checkoutRequestId: payload.checkoutRequestId },
      });
      if (!payment || payment.method !== "MPESA" || !payment.saleId) {
        throw new NotFoundException("Pending M-Pesa payment not found");
      }
      await tx.$executeRaw`SELECT pg_advisory_xact_lock(hashtext(${payment.saleId + ":return"}))`;
      payment = await tx.payment.findUnique({
        where: { checkoutRequestId: payload.checkoutRequestId },
      });
      if (!payment) throw new NotFoundException("Pending M-Pesa payment not found");
      const amountMatches =
        receivedAmountCents === undefined ||
        receivedAmountCents === cents(payment.amount);
      let receiptMatches =
        payload.resultCode !== 0 ||
        /^[A-Za-z0-9]{6,32}$/.test(payload.receiptNumber ?? "");
      if (payload.resultCode === 0 && receiptMatches && payload.receiptNumber) {
        const receiptNumber = payload.receiptNumber.toUpperCase();
        await tx.$executeRaw`SELECT pg_advisory_xact_lock(hashtext(${payment.businessId + ":mpesa-receipt:" + receiptNumber}))`;
        const duplicateReceipt = await tx.payment.findFirst({
          where: {
            businessId: payment.businessId,
            method: "MPESA",
            reference: { equals: receiptNumber, mode: "insensitive" },
            id: { not: payment.id },
          },
          select: { id: true },
        });
        if (duplicateReceipt) receiptMatches = false;
      }
      const paid =
        payload.resultCode === 0 && amountMatches && receiptMatches;
      const nextStatus = paid ? "PAID" : "FAILED";
      if (payment.status !== "PENDING" && payment.status !== "INITIATING") {
        if (payment.status === nextStatus) {
          return { accepted: true, replayed: true, status: payment.status };
        }
        throw new BadRequestException("Payment has already been finalized");
      }
      const sale = await tx.sale.findFirst({
        where: { id: payment.saleId, businessId: payment.businessId },
      });
      if (!sale) throw new NotFoundException("Sale not found");
      if (sale.customerId) {
        await tx.$executeRaw`SELECT pg_advisory_xact_lock(hashtext(${sale.customerId + ":customer"}))`;
      }
      await tx.payment.update({
        where: { id: payment.id },
        data: {
          status: nextStatus,
          settledAt: paid ? new Date() : null,
          reference: payload.receiptNumber ?? payment.reference,
        },
      });
      if (paid) {
        const paymentCents = cents(payment.amount);
        const saleDueCents = cents(sale.balanceDue);
        if (paymentCents > saleDueCents) {
          throw new BadRequestException("M-Pesa amount exceeds the current sale balance");
        }
        const due = money(Math.max(0, saleDueCents - paymentCents));
        const status =
          sale.status === "partially_returned"
            ? "partially_returned"
            : due === 0
              ? "completed"
              : "partially_paid";
        await tx.sale.update({
          where: { id: sale.id },
          data: {
            amountPaid: { increment: payment.amount },
            balanceDue: due,
            status,
          },
        });
        if (sale.customerId) {
          const customer = await tx.customer.findFirst({
            where: { id: sale.customerId, businessId: sale.businessId },
          });
          if (!customer || cents(customer.balance) < paymentCents) {
            throw new BadRequestException(
              "Customer balance is inconsistent with the pending payment",
            );
          }
          await tx.customer.update({
            where: { id: sale.customerId },
            data: { balance: { decrement: payment.amount } },
          });
        }
      } else if (sale.status === "payment_pending") {
        await tx.sale.update({
          where: { id: sale.id },
          data: { status: Number(sale.amountPaid) > 0 ? "partially_paid" : "unpaid" },
        });
      }
      const receipt = await tx.receipt.findUnique({ where: { saleId: sale.id } });
      if (receipt) {
        const old = receipt.snapshot as Record<string, any>;
        const updatedPayments = (old.payments as any[] | undefined)?.map(
          (row) =>
            row.method === "MPESA" && row.status === "PENDING"
              ? {
                  ...row,
                  amount: Number(payment!.amount),
                  status: nextStatus,
                  reference: payload.receiptNumber ?? row.reference,
                }
              : row,
        );
        const nextAmountPaid = paid
          ? money(cents(sale.amountPaid) + cents(payment.amount))
          : Number(sale.amountPaid);
        const nextBalanceDue = paid
          ? money(Math.max(0, cents(sale.balanceDue) - cents(payment.amount)))
          : Number(sale.balanceDue);
        await tx.receipt.update({
          where: { id: receipt.id },
          data: {
            snapshot: {
              ...old,
              ...(updatedPayments ? { payments: updatedPayments } : {}),
              paymentStatus: nextStatus,
              amountPaid: nextAmountPaid,
              balanceDue: nextBalanceDue,
              paymentReference: payload.receiptNumber ?? null,
            },
          },
        });
      }
      await tx.auditLog.create({
        data: {
          businessId: payment.businessId,
          userId: sale.userId,
          action: paid ? "payment.mpesa.confirmed" : "payment.mpesa.failed",
          entity: "payment",
          entityId: payment.id,
          meta: {
            checkoutRequestId: payment.checkoutRequestId,
            receiptNumber: payload.receiptNumber ?? null,
            resultCode: payload.resultCode,
            ...(receivedAmountCents !== undefined
              ? {
                  receivedAmount:
                    receivedAmountCents >= 0
                      ? money(receivedAmountCents)
                      : null,
                  amountMatched: amountMatches,
                }
              : {}),
            ...(payload.resultCode === 0 && !receiptMatches
              ? { receiptNumberMissingInvalidOrDuplicate: true }
              : {}),
          },
        },
      });
      if (paid) {
        await tx.auditLog.create({
          data: {
            businessId: payment.businessId,
            userId: sale.userId,
            action: "sale.completed",
            entity: "sale",
            entityId: sale.id,
            meta: {
              saleNumber: sale.saleNumber,
              total: Number(sale.total),
              amountPaid: money(cents(sale.amountPaid) + cents(payment.amount)),
              balanceDue: money(
                Math.max(0, cents(sale.balanceDue) - cents(payment.amount)),
              ),
              paymentId: payment.id,
              mpesaReceipt: payload.receiptNumber ?? null,
            },
          },
        });
      }
      return {
        accepted: true,
        status: nextStatus,
        ...(payload.resultCode === 0 && !amountMatches
          ? { message: "Amount mismatch; payment needs manual reconciliation" }
          : {}),
      };
    });
  }

  async startStkPush(user: any, paymentId: string, phone: string) {
    if (process.env.MPESA_MODE !== "daraja" || !this.hasDarajaConfig()) {
      throw new ServiceUnavailableException("Live M-Pesa STK Push is not configured");
    }
    const normalizedPhone = normalizeKenyanPhone(phone);
    if (!/^0[17]\d{8}$/.test(normalizedPhone)) {
      throw new BadRequestException("Enter a valid Kenyan mobile number");
    }

    const payment = await this.db.$transaction(async (tx) => {
      await tx.$executeRaw`SELECT pg_advisory_xact_lock(hashtext(${paymentId + ":mpesa-stk"}))`;
      const current = await tx.payment.findFirst({
        where: {
          id: paymentId,
          businessId: user.businessId,
          method: "MPESA",
          sale: { businessId: user.businessId },
        },
        include: { sale: true },
      });
      if (!current?.sale) throw new NotFoundException("M-Pesa payment not found");
      if (current.status === "PAID") {
        throw new BadRequestException("This M-Pesa payment is already confirmed");
      }
      if (
        current.status === "PENDING" &&
        current.checkoutRequestId &&
        !current.checkoutRequestId.startsWith("pending_")
      ) {
        return null;
      }
      if (!["PENDING", "FAILED"].includes(current.status)) {
        throw new BadRequestException("This M-Pesa request is already being processed");
      }
      if (cents(current.amount) % 100 !== 0) {
        throw new BadRequestException(
          "M-Pesa STK Push requires a whole-shilling total. Use manual M-Pesa confirmation instead.",
        );
      }
      await tx.payment.update({
        where: { id: current.id },
        data: { status: "INITIATING", checkoutRequestId: null },
      });
      await tx.sale.update({
        where: { id: current.saleId! },
        data: { status: "payment_pending" },
      });
      return current;
    });

    if (!payment) {
      const current = await this.db.payment.findFirst({
        where: { id: paymentId, businessId: user.businessId },
        select: { id: true, status: true, checkoutRequestId: true },
      });
      return {
        id: current?.id,
        status: current?.status,
        alreadyInitiated: true,
      };
    }

    try {
      const sale = payment.sale!;
      const timestamp = new Date(Date.now() + 3 * 60 * 60 * 1000)
        .toISOString()
        .replace(/[-:TZ.]/g, "")
        .slice(0, 14);
      const shortcode = process.env.MPESA_SHORTCODE!;
      const passkey = process.env.MPESA_PASSKEY!;
      const transactionType =
        process.env.MPESA_TRANSACTION_TYPE ?? "CustomerPayBillOnline";
      const password = Buffer.from(
        `${shortcode}${passkey}${timestamp}`,
      ).toString("base64");
      const phoneNumber = `254${normalizedPhone.slice(1)}`;
      const origin =
        process.env.MPESA_ENVIRONMENT === "production"
          ? "https://api.safaricom.co.ke"
          : "https://sandbox.safaricom.co.ke";
      const token = await this.accessToken(origin);
      const callbackUrl = this.providerCallbackUrl();
      const response = await fetch(
        `${origin}/mpesa/stkpush/v1/processrequest`,
        {
          method: "POST",
          headers: {
            Authorization: `Bearer ${token}`,
            "Content-Type": "application/json",
          },
          signal: AbortSignal.timeout(15_000),
          body: JSON.stringify({
            BusinessShortCode: shortcode,
            Password: password,
            Timestamp: timestamp,
            TransactionType: transactionType,
            Amount: Math.round(Number(payment.amount)),
            PartyA: phoneNumber,
            PartyB: shortcode,
            PhoneNumber: phoneNumber,
            CallBackURL: callbackUrl,
            AccountReference: sale.saleNumber.slice(0, 12),
            TransactionDesc: `StockPesa ${sale.saleNumber}`.slice(0, 20),
          }),
        },
      );
      const result = await response.json().catch(() => null);
      const checkoutRequestId = result?.CheckoutRequestID;
      if (
        !response.ok ||
        result?.ResponseCode !== "0" ||
        typeof checkoutRequestId !== "string" ||
        checkoutRequestId.length === 0
      ) {
        throw new Error("Safaricom did not accept the STK Push request");
      }
      await this.db.payment.update({
        where: { id: payment.id },
        data: {
          status: "PENDING",
          checkoutRequestId,
        },
      });
      await this.db.auditLog.create({
        data: {
          businessId: payment.businessId,
          userId: user.sub,
          action: "payment.mpesa.stk_requested",
          entity: "payment",
          entityId: payment.id,
          meta: {
            saleId: payment.saleId,
            checkoutRequestId,
            amount: Number(payment.amount),
          },
        },
      });
      return {
        id: payment.id,
        status: "PENDING",
        checkoutRequestId,
        message: "Waiting for customer approval on their phone",
      };
    } catch (error) {
      await this.db.$transaction(async (tx) => {
        await tx.payment.updateMany({
          where: { id: payment.id, status: "INITIATING" },
          data: { status: "FAILED" },
        });
        await tx.sale.updateMany({
          where: { id: payment.saleId!, status: "payment_pending" },
          data: { status: Number(payment.sale!.amountPaid) > 0 ? "partially_paid" : "unpaid" },
        });
      });
      if (error instanceof BadRequestException) throw error;
      throw new ServiceUnavailableException(
        "M-Pesa could not start the STK Push. Check the phone number and connection, then retry or enter the confirmed M-Pesa code.",
      );
    }
  }

  private async accessToken(origin: string) {
    if (this.cachedAccessToken && Date.now() < this.accessTokenExpiresAt) {
      return this.cachedAccessToken;
    }
    const credentials = Buffer.from(
      `${process.env.MPESA_CONSUMER_KEY}:${process.env.MPESA_CONSUMER_SECRET}`,
    ).toString("base64");
    const response = await fetch(
      `${origin}/oauth/v1/generate?grant_type=client_credentials`,
      {
        headers: { Authorization: `Basic ${credentials}` },
        signal: AbortSignal.timeout(10_000),
      },
    );
    const result = await response.json().catch(() => null);
    if (!response.ok || typeof result?.access_token !== "string") {
      throw new ServiceUnavailableException("Could not connect to M-Pesa");
    }
    this.cachedAccessToken = result.access_token;
    this.accessTokenExpiresAt =
      Date.now() + Math.max(0, Number(result.expires_in ?? 3600) - 60) * 1000;
    return this.cachedAccessToken;
  }

  private providerCallbackUrl() {
    const callback = new URL(process.env.MPESA_CALLBACK_URL!);
    if (callback.protocol !== "https:") {
      throw new ServiceUnavailableException(
        "M-Pesa callback URL must use HTTPS",
      );
    }
    callback.pathname = `${callback.pathname.replace(/\/$/, "")}/payments/mpesa/daraja-callback`;
    callback.searchParams.set("token", this.callbackToken());
    return callback.toString();
  }

  async status(user: any, paymentId: string) {
    const payment = await this.db.payment.findFirst({
      where: {
        id: paymentId,
        businessId: user.businessId,
        method: "MPESA",
      },
      select: {
        id: true,
        saleId: true,
        amount: true,
        status: true,
        reference: true,
        checkoutRequestId: true,
      },
    });
    if (!payment) throw new NotFoundException("M-Pesa payment not found");
    return payment;
  }

  async manualConfirm(user: any, paymentId: string, input: ManualMpesaDto) {
    const receiptNumber = input.receiptNumber.trim().toUpperCase();
    return this.db.$transaction(async (tx) => {
      let payment = await tx.payment.findFirst({
        where: {
          id: paymentId,
          businessId: user.businessId,
          method: "MPESA",
          sale: { businessId: user.businessId },
        },
      });
      if (!payment?.saleId) throw new NotFoundException("M-Pesa payment not found");
      await tx.$executeRaw`SELECT pg_advisory_xact_lock(hashtext(${payment.saleId + ":return"}))`;
      await tx.$executeRaw`SELECT pg_advisory_xact_lock(hashtext(${user.businessId + ":mpesa-receipt:" + receiptNumber}))`;
      payment = await tx.payment.findUnique({ where: { id: paymentId } });
      if (!payment) throw new NotFoundException("M-Pesa payment not found");
      const existingReceipt = await tx.payment.findFirst({
        where: {
          businessId: user.businessId,
          method: "MPESA",
          reference: { equals: receiptNumber, mode: "insensitive" },
          id: { not: paymentId },
        },
        select: { id: true },
      });
      if (existingReceipt) {
        throw new BadRequestException("This M-Pesa confirmation code was already recorded");
      }
      if (payment.status === "PAID") {
        if (payment.reference?.toUpperCase() === receiptNumber) {
          return { accepted: true, replayed: true, status: "PAID" };
        }
        throw new BadRequestException("Payment has already been confirmed");
      }
      if (!["PENDING", "FAILED"].includes(payment.status)) {
        throw new BadRequestException("Payment cannot be confirmed manually yet");
      }
      const sale = await tx.sale.findFirst({
        where: { id: payment.saleId, businessId: user.businessId },
      });
      if (!sale) throw new NotFoundException("Sale not found");
      const amountCents = cents(input.amount);
      const dueCents = cents(sale.balanceDue);
      if (amountCents <= 0 || amountCents > cents(payment.amount) || amountCents > dueCents) {
        throw new BadRequestException(
          "M-Pesa amount must be above zero and no more than the outstanding sale balance",
        );
      }
      if (sale.customerId) {
        await tx.$executeRaw`SELECT pg_advisory_xact_lock(hashtext(${sale.customerId + ":customer"}))`;
        const customer = await tx.customer.findFirst({
          where: { id: sale.customerId, businessId: sale.businessId },
        });
        if (!customer || cents(customer.balance) < amountCents) {
          throw new BadRequestException("Customer balance is inconsistent with the sale");
        }
        await tx.customer.update({
          where: { id: customer.id },
          data: { balance: { decrement: money(amountCents) } },
        });
      }
      const amount = money(amountCents);
      const balanceDue = money(dueCents - amountCents);
      const amountPaid = money(cents(sale.amountPaid) + amountCents);
      const status = balanceDue === 0 ? "completed" : "partially_paid";
      await tx.payment.update({
        where: { id: payment.id },
        data: {
          amount,
          reference: receiptNumber,
          status: "PAID",
          settledAt: new Date(),
        },
      });
      await tx.sale.update({
        where: { id: sale.id },
        data: { amountPaid, balanceDue, status },
      });
      const receipt = await tx.receipt.findUnique({ where: { saleId: sale.id } });
      if (receipt) {
        const old = receipt.snapshot as Record<string, any>;
        const payments = (old.payments as any[] | undefined)?.map((row) =>
          row.method === "MPESA" && row.status !== "PAID"
            ? {
                ...row,
                amount: Number(amount),
                status: "PAID",
                reference: receiptNumber,
              }
            : row,
        );
        await tx.receipt.update({
          where: { id: receipt.id },
          data: {
            snapshot: {
              ...old,
              ...(payments ? { payments } : {}),
              paymentStatus: balanceDue === 0 ? "PAID" : "PARTIALLY_PAID",
              amountPaid: Number(amountPaid),
              balanceDue: Number(balanceDue),
              paymentReference: receiptNumber,
            },
          },
        });
      }
      await tx.auditLog.create({
        data: {
          businessId: user.businessId,
          userId: user.sub,
          action: "payment.mpesa.manual_confirmed",
          entity: "payment",
          entityId: payment.id,
          meta: {
            saleId: sale.id,
            receiptNumber,
            amount: Number(amount),
            priorStatus: payment.status,
          },
        },
      });
      return { accepted: true, status: "PAID", amount, balanceDue };
    });
  }

  async mockConfirm(user: any, id: string) {
    if (process.env.MPESA_MODE !== "mock") {
      throw new ForbiddenException("M-Pesa mock mode is disabled");
    }
    const payment = await this.db.payment.findFirst({
      where: {
        id,
        businessId: user.businessId,
        method: "MPESA",
        status: "PENDING",
      },
    });
    if (!payment?.checkoutRequestId) {
      throw new NotFoundException("Pending M-Pesa payment not found");
    }
    const payload: MpesaCallbackDto = {
      checkoutRequestId: payment.checkoutRequestId,
      resultCode: 0,
      receiptNumber: `MOCK-${payment.id.slice(0, 8).toUpperCase()}`,
    };
    return this.callback(payload, this.signature(payload));
  }
}

@Controller("payments/mpesa")
class MpesaController {
  constructor(private mpesa: MpesaService) {}

  @Get("config") config() {
    return this.mpesa.config();
  }

  @Post("callback")
  callback(
    @Body() body: MpesaCallbackDto,
    @Headers("x-mpesa-signature") signature?: string,
  ) {
    return this.mpesa.callback(body, signature);
  }

  @Post("daraja-callback")
  darajaCallback(@Body() body: unknown, @Query("token") token?: string) {
    return this.mpesa.darajaCallback(body, token);
  }

  @UseGuards(AuthGuard)
  @Roles("OWNER", "MANAGER", "CASHIER")
  @Post(":id/stk-push")
  stkPush(
    @Me() user: any,
    @Param("id", ParseUUIDPipe) id: string,
    @Body() body: StkPushDto,
  ) {
    return this.mpesa.startStkPush(user, id, body.phone);
  }

  @UseGuards(AuthGuard)
  @Roles("OWNER", "MANAGER", "CASHIER")
  @Get(":id/status")
  status(@Me() user: any, @Param("id", ParseUUIDPipe) id: string) {
    return this.mpesa.status(user, id);
  }

  @UseGuards(AuthGuard)
  @Roles("OWNER", "MANAGER", "CASHIER")
  @Post(":id/manual-confirm")
  manualConfirm(
    @Me() user: any,
    @Param("id", ParseUUIDPipe) id: string,
    @Body() body: ManualMpesaDto,
  ) {
    return this.mpesa.manualConfirm(user, id, body);
  }

  @UseGuards(AuthGuard)
  @Roles("OWNER", "MANAGER", "CASHIER")
  @Post("mock/:id/confirm")
  mock(@Me() user: any, @Param("id", ParseUUIDPipe) id: string) {
    return this.mpesa.mockConfirm(user, id);
  }
}

@Module({ controllers: [MpesaController], providers: [MpesaService, AuthGuard] })
export class PaymentsModule {}
